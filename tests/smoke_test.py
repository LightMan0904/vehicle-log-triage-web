#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Smoke test: register, per-user isolation, case create/filter/export.

Prerequisites: the app is running (default http://127.0.0.1:8765) and httpx is installed.
Usage:  python tests/smoke_test.py [base_url]
The test does NOT call any LLM API.
"""
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8765').rstrip('/')


def wait_health():
    for _ in range(30):
        try:
            if httpx.get(BASE + '/api/health', timeout=2).json().get('ok'):
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit('服务未启动：' + BASE)


def register(client, username):
    r = client.post(BASE + '/api/auth/register', json={'username': username, 'password': '1234'})
    if r.status_code != 200:
        r = client.post(BASE + '/api/auth/login', json={'username': username, 'password': '1234'})
    r.raise_for_status()


def main():
    wait_health()
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    register(a, 'smoke_a_' + suffix)
    register(b, 'smoke_b_' + suffix)

    me_a = a.get(BASE + '/api/me').json()
    me_b = b.get(BASE + '/api/me').json()
    assert me_a['provider'] == 'deepseek' and not me_a['has_key']
    assert me_b['provider'] == 'deepseek' and not me_b['has_key']
    print('OK  账号隔离：新账号默认 DeepSeek / 未配置 Key')

    provs = a.get(BASE + '/api/providers').json()
    assert len(provs) >= 5, 'providers too few'
    print('OK  厂商列表：%d 个' % len(provs))

    body = {
        'title': 'smoke case ' + suffix, 'event_time': '2026-01-01 10:00:05',
        'time_type': 'pc', 'project': 'demo', 'module': 'ota', 'version': 'v0',
        'symptom': 'demo: platform pushed task but device did not download',
        'grade': 'P1', 'output_mode': 'lite',
    }
    case = a.post(BASE + '/api/cases', json=body).json()
    cid = case['id']
    log_text = '\n'.join([
        '[10:00:01:000]2026-01-01 10:00:00 INFO  boot',
        '[10:00:02:100]2026-01-01 10:00:01 WARN  payload parse fail msgId=0x55',
        '[10:00:03:000]2026-01-01 10:00:02 INFO  state: waiting',
    ])
    r = a.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'demo.log'},
               content=log_text.encode(), headers={'Content-Type': 'application/octet-stream'})
    r.raise_for_status()
    r = a.post(BASE + '/api/cases/%s/preprocess' % cid)
    r.raise_for_status()
    assert r.json()['preprocess']['evidence_chars'] > 0
    print('OK  案件创建 + 预处理：%s' % cid)

    hits = a.get(BASE + '/api/cases', params={'q': 'smoke', 'project': 'demo', 'module': 'ota'}).json()
    assert any(x['id'] == cid for x in hits)
    miss = a.get(BASE + '/api/cases', params={'q': 'no-such-keyword-xyz'}).json()
    assert not miss
    print('OK  模糊搜索 + 项目/模块筛选')

    x = a.get(BASE + '/api/cases/export.xlsx', params={'project': 'demo'})
    assert x.status_code == 200 and len(x.content) > 2000
    print('OK  案件库导出 Excel：%d bytes' % len(x.content))

    r = b.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'})
    assert r.status_code == 400, 'user without key should be rejected'
    print('OK  未配置 Key 时分析被拒绝')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
