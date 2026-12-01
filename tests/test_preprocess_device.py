#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Server test: device-time custom preprocessing window (extra 10 minutes each side)."""
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8788').rstrip('/')
LOG = (
    '[18:20:00:000]2026-11-24 18:20:00 INFO  early line\n'
    '[18:47:21:000]2026-11-24 18:47:21 INFO  event line\n'
    '[18:47:30:000]2026-11-24 18:47:30 WARN  after line\n'
)


def wait_health():
    for _ in range(40):
        try:
            if httpx.get(BASE + '/api/health', timeout=2).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise SystemExit('server not ready: ' + BASE)


def main():
    wait_health()
    suffix = uuid.uuid4().hex[:6]
    c = httpx.Client(timeout=120)
    c.post(BASE + '/api/auth/register',
           json={'username': 'dev_' + suffix, 'password': '123456'}).raise_for_status()
    case = c.post(BASE + '/api/cases', json={
        'title': '设备时间窗口测试 ' + suffix, 'event_time': '2026-11-24 18:47:21',
        'time_type': 'device', 'project': 'demo', 'module': 'OTA', 'symptom': 'x', 'grade': 'P1',
    }).json()
    cid = case['id']
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'dev.log'},
           content=LOG.encode(), headers={'Content-Type': 'application/octet-stream'}).raise_for_status()

    r = c.post(BASE + '/api/cases/%s/preprocess' % cid,
               json={'window_before_min': 5, 'window_after_min': 10})
    assert r.status_code == 200, r.text
    pre = r.json()['preprocess']
    assert pre['options'] == {'window_before_min': 5, 'window_after_min': 10}, pre['options']
    # device time adds 10 minutes to both sides: 18:32:21 - 19:07:21, so the
    # 18:20 early line must stay outside while 18:47 lines are inside.
    assert pre['files'][0]['lines_in_window'] == 2, pre['files'][0]
    print('OK  设备时间自定义窗口 5/10（额外各加 10 分钟），命中 2 行')

    r = c.post(BASE + '/api/cases/%s/preprocess' % cid,
               json={'window_before_min': 20, 'window_after_min': 10})
    assert r.status_code == 200, r.text
    assert r.json()['preprocess']['files'][0]['lines_in_window'] == 3
    print('OK  放宽前窗口到 20 分钟后命中 3 行')

    for body in ({'window_before_min': 31}, {'window_after_min': 121}):
        r = c.post(BASE + '/api/cases/%s/preprocess' % cid, json=body)
        assert r.status_code == 400, (body, r.status_code, r.text)
    print('OK  设备时间窗口边界校验 1~30 / 1~120')
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
