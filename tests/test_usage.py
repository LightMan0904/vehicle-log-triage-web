#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Server test: per-user token usage endpoint (mock model)."""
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


def analyze_mock(c, title):
    case = c.post(BASE + '/api/cases', json={
        'title': title, 'event_time': '2026-11-24 18:47:21', 'time_type': 'pc',
        'project': 'demo', 'module': 'OTA', 'symptom': 'x', 'grade': 'P1',
    }).json()
    cid = case['id']
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'x.log'},
           content=b'[18:47:24:000]2026-11-24 18:47:21 WARN msgId=0x55\n',
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    c.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    r = c.post(BASE + '/api/cases/%s/analyze' % cid, json={})
    assert r.status_code == 200, r.text
    wait_idle(c, cid)


def main():
    wait_health()
    suffix = uuid.uuid4().hex[:6]
    c = httpx.Client(timeout=120)
    c.post(BASE + '/api/auth/register',
           json={'username': 'use_' + suffix, 'password': '123456'}).raise_for_status()
    c.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    analyze_mock(c, '用量测试 A ' + suffix)
    analyze_mock(c, '用量测试 B ' + suffix)

    r = c.get(BASE + '/api/me/usage', params={'days': 7})
    assert r.status_code == 200, r.text
    d = r.json()
    assert len(d['days']) == 7, d
    assert d['today']['analyses'] >= 2, d['today']
    assert d['totals']['analyses'] >= 2 and d['totals']['calls'] >= 0
    assert d['totals']['prompt_tokens'] >= 0 and d['totals']['completion_tokens'] >= 0
    assert all(set(x) == {'date', 'prompt_tokens', 'completion_tokens', 'calls', 'analyses'}
               for x in d['days'])
    print('OK  自己的 7 天用量：analyses=%d calls=%d tokens=%d/%d'
          % (d['totals']['analyses'], d['totals']['calls'],
             d['totals']['prompt_tokens'], d['totals']['completion_tokens']))

    b = httpx.Client(timeout=60)
    b.post(BASE + '/api/auth/register',
           json={'username': 'use_b_' + suffix, 'password': '123456'}).raise_for_status()
    d2 = b.get(BASE + '/api/me/usage', params={'days': 7}).json()
    assert d2['totals']['analyses'] == 0, d2
    print('OK  其他用户看不到别人的用量')

    assert c.get(BASE + '/api/me/usage', params={'days': 0}).json()['days']
    assert len(c.get(BASE + '/api/me/usage', params={'days': 999}).json()['days']) == 90
    print('OK  days 参数自动夹取到 1~90')
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
