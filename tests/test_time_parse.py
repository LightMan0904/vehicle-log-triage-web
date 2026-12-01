#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Time parsing + preprocessing/analysis guard test.

Unit part runs offline; server part requires a **fresh isolated data dir** server:
    python tests/test_time_parse.py [base_url]
"""
import os
import sys
import time
import uuid

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from triage import timeutil  # noqa: E402

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8766').rstrip('/')


def check_unit():
    cases = {
        '2026-11-24 18:47:21': '2026-11-24 18:47:21',
        '2026/11/24 18:47': '2026-11-24 18:47:00',
        '2026.11.24 18:47:21': '2026-11-24 18:47:21',
        '2026-11-24T18:47:21': '2026-11-24 18:47:21',
        '2026年11月24日 18点47分21秒': '2026-11-24 18:47:21',
        '2026年11月24日 18:47:21': '2026-11-24 18:47:21',
    }
    for raw, want in cases.items():
        got = timeutil.canonical_event_time(raw)
        assert got == want, (raw, got, want)
    assert timeutil.window_seconds('2026年11月24日 18点47分21秒') == (
        67521, 68001, '18:45:21 - 18:53:21')
    assert timeutil.window_seconds('2026-11-24 18:47:21', 'device') == (
        66921, 68601, '18:35:21 - 19:03:21')
    for bad in ('', '昨天下午', '2026-13-40 99:99', 'not a time'):
        assert timeutil.canonical_event_time(bad) is None, bad
    print('OK  timeutil：中文/斜杠/点/ISO/纯时间/非法格式')


def wait_health():
    for _ in range(40):
        try:
            r = httpx.get(BASE + '/api/health', timeout=2)
            if r.status_code == 200 and r.json().get('ok'):
                return r.json()
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit('服务未启动：' + BASE)


def check_server():
    wait_health()
    suffix = uuid.uuid4().hex[:6]
    c = httpx.Client(timeout=120)
    c.post(BASE + '/api/auth/register', json={'username': 'tp_admin_' + suffix,
                                              'password': '123456'}).raise_for_status()

    r = c.post(BASE + '/api/cases', json={
        'title': '时间解析测试 ' + suffix, 'event_time': '2026年11月24日 18点47分21秒',
        'time_type': 'pc', 'project': 'demo', 'module': 'OTA', 'symptom': '测试',
        'grade': 'P1', 'output_mode': 'lite',
    })
    assert r.status_code == 200, r.text
    case = r.json()
    assert case['event_time'] == '2026-11-24 18:47:21', case['event_time']
    assert case.get('event_time_raw') == '2026年11月24日 18点47分21秒'
    print('OK  创建BUG：中文时间 -> 规范存储（保留原文）')

    bad = c.post(BASE + '/api/cases', json={
        'title': '坏时间 ' + suffix, 'event_time': '昨天下午', 'time_type': 'pc',
    })
    assert bad.status_code == 400
    print('OK  非法时间创建 -> 400')

    cid = case['id']
    log = ('[18:45:22:000]2026-11-24 18:45:22 INFO boot\n'
           '[18:47:21:000]2026-11-24 18:47:21 WARN payload parse fail msgId=0x55\n'
           '[18:52:00:000]2026-11-24 18:52:00 INFO idle\n').encode()
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'x.log'}, content=log,
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    r = c.post(BASE + '/api/cases/%s/preprocess' % cid)
    assert r.status_code == 200, r.text
    pre = r.json()['preprocess']
    assert pre['window'] == '18:45:21 - 18:53:21', pre.get('window')
    info = pre['files'][0]
    assert info['lines_total'] == 3 and info['lines_in_window'] == 3, info
    assert pre['evidence_chars'] > 300, pre.get('evidence_chars')
    assert pre.get('evidence_version') == 'v2', pre.get('evidence_version')
    em = pre.get('evidence_manifest') or {}
    assert em.get('version') == 'v2', em
    assert any((f.get('selected') or 0) > 0 for f in em.get('files') or []), em
    print('OK  中文时间BUG预处理：时间窗正确、日志切片非空、证据清单 v2 生效')

    # analysis before preprocess -> 400
    c2 = c.post(BASE + '/api/cases', json={
        'title': '未预处理 ' + suffix, 'event_time': '2026-11-24 18:47:21',
        'time_type': 'pc', 'symptom': 'x',
    }).json()
    c.post(BASE + '/api/cases/%s/upload' % c2['id'], params={'name': 'y.log'},
           content=b'[10:00:01:000]2026-11-24 10:00:01 INFO x\n',
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    r = c.post(BASE + '/api/cases/%s/analyze' % c2['id'], json={'output_mode': 'lite'})
    assert r.status_code == 400 and '预处理' in r.text, r.text
    print('OK  未预处理直接分析 -> 400')

    # no lines in window -> preprocess 400
    r = c.post(BASE + '/api/cases/%s/preprocess' % c2['id'])
    assert r.status_code == 400 and '时间窗' in r.text, r.text
    print('OK  时间窗内无日志行 -> 预处理 400（不再静默空证据）')

    # edit with Chinese time -> canonical
    cur = c.get(BASE + '/api/cases/%s' % cid).json()
    c.patch(BASE + '/api/cases/%s' % cid, json={'event_time': '2026年11月24日 18点48分00秒',
                                               'version': cur['version']}).raise_for_status()
    got = c.get(BASE + '/api/cases/%s' % cid).json()['event_time']
    assert got == '2026-11-24 18:48:00', got
    print('OK  编辑BUG：中文时间 -> 规范存储')


def main():
    check_unit()
    check_server()
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
