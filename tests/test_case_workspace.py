#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Server test: existing-BUG attachment lifecycle, stale flags and re-analysis."""
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8788').rstrip('/')


def wait_health():
    for _ in range(40):
        try:
            if httpx.get(BASE + '/api/health', timeout=2).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit('server not ready: ' + BASE)


def wait_idle(c, cid, timeout=30):
    for _ in range(int(timeout * 10)):
        cc = c.get(BASE + '/api/cases/%s' % cid).json()
        if not cc.get('active_analysis') and cc.get('status') not in ('analyzing', 'preprocessing'):
            return cc
        time.sleep(0.1)
    raise AssertionError('case not idle')


def main():
    wait_health()
    suffix = uuid.uuid4().hex[:6]
    c = httpx.Client(timeout=120)
    c.post(BASE + '/api/auth/register',
           json={'username': 'ws_' + suffix, 'password': '123456'}).raise_for_status()
    c.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    case = c.post(BASE + '/api/cases', json={
        'title': '现有 BUG 附件循环测试 ' + suffix, 'event_time': '2026-11-24 18:47:21',
        'time_type': 'pc', 'project': 'demo', 'module': 'OTA', 'symptom': '0x8108', 'grade': 'P1',
    }).json()
    cid = case['id']
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'a.log'},
           content=b'[18:47:21:000]2026-11-24 18:47:21 INFO  Receive 0X8108\n',
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    c.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    assert not (c.get(BASE + '/api/cases/%s' % cid).json()['preprocess'].get('stale'))
    print('OK  初始附件 + 预处理')

    # upload another attachment -> stale
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'b.log'},
           content=b'[18:47:22:000]2026-11-24 18:47:22 INFO  extra\n',
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    cc = c.get(BASE + '/api/cases/%s' % cid).json()
    assert {x['name'] for x in cc['files']} == {'a.log', 'b.log'}
    assert cc['preprocess'].get('stale') is True
    assert c.post(BASE + '/api/cases/%s/analyze' % cid, json={}).status_code == 409
    print('OK  追加附件后可查看附件列表；预处理标记 stale，分析被拒')

    # delete attachment -> still stale, file gone
    c.delete(BASE + '/api/cases/%s/files' % cid, params={'name': 'b.log'}).raise_for_status()
    cc = c.get(BASE + '/api/cases/%s' % cid).json()
    assert [x['name'] for x in cc['files']] == ['a.log']
    assert cc['preprocess'].get('stale') is True
    print('OK  删除附件后 stale 仍保持')

    # reprocess custom window, analyze with mock
    r = c.post(BASE + '/api/cases/%s/preprocess' % cid,
               json={'window_before_min': 3, 'window_after_min': 8})
    assert r.status_code == 200, r.text
    cc = c.get(BASE + '/api/cases/%s' % cid).json()
    assert cc['preprocess']['options'] == {'window_before_min': 3, 'window_after_min': 8}
    assert not cc['preprocess'].get('stale')
    assert c.post(BASE + '/api/cases/%s/analyze' % cid, json={}).status_code == 200
    wait_idle(c, cid)
    print('OK  重预处理清除 stale，mock 分析成功')

    # edit event time -> stale again
    cc = c.get(BASE + '/api/cases/%s' % cid).json()
    r = c.patch(BASE + '/api/cases/%s' % cid, json={
        'event_time': '2026-11-24 18:48:00', 'version': cc['version'],
    })
    assert r.status_code == 200, r.text
    assert r.json()['preprocess'].get('stale') is True
    assert c.post(BASE + '/api/cases/%s/analyze' % cid, json={}).status_code == 409
    print('OK  修改问题时间后再次 stale，分析被拒')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
