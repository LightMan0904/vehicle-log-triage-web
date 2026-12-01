#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Server test: preprocessing window options + stale invalidation (mock model)."""
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8788').rstrip('/')
LOG = (
    '[18:47:21:000]2026-11-24 18:47:21 INFO  Receive 0X8108 Data.Len=218\n'
    '[18:47:30:000]2026-11-24 18:47:30 WARN  payload parse fail msgId=0x55\n'
    '[18:49:00:000]2026-11-24 18:49:00 INFO  line outside narrow window\n'
    '[19:00:00:000]2026-11-24 19:00:00 INFO  late line outside default window\n'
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


def wait_idle(c, cid, timeout=30):
    for _ in range(int(timeout * 10)):
        cc = c.get(BASE + '/api/cases/%s' % cid).json()
        if not cc.get('active_analysis') and cc.get('status') not in ('analyzing', 'preprocessing'):
            return cc
        time.sleep(0.1)
    raise AssertionError('case not idle')


def mk_case(c, suffix, event_time='2026-11-24 18:47:21'):
    case = c.post(BASE + '/api/cases', json={
        'title': '预处理选项测试 BUG ' + suffix, 'event_time': event_time, 'time_type': 'pc',
        'project': 'demo', 'module': 'OTA', 'symptom': '0x8108 后无动作', 'grade': 'P1',
    }).json()
    cid = case['id']
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'a.log'},
           content=LOG.encode(), headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    return cid


def main():
    wait_health()
    suffix = uuid.uuid4().hex[:6]
    c = httpx.Client(timeout=120)
    c.post(BASE + '/api/auth/register', json={'username': 'pre_' + suffix, 'password': '123456'}).raise_for_status()
    c.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()

    cid = mk_case(c, suffix)
    # default window, old no-body call remains compatible
    r = c.post(BASE + '/api/cases/%s/preprocess' % cid)
    assert r.status_code == 200, r.text
    pre = r.json()['preprocess']
    assert pre['options'] == {'window_before_min': 2, 'window_after_min': 6}, pre
    assert pre['files'][0]['lines_in_window'] == 3, pre['files'][0]
    print('OK  默认窗口 2/6 兼容旧调用，窗口内 3 行')

    # custom wider window includes 19:00 line
    r = c.post(BASE + '/api/cases/%s/preprocess' % cid,
               json={'window_before_min': 5, 'window_after_min': 15})
    assert r.status_code == 200, r.text
    pre = r.json()['preprocess']
    assert pre['options'] == {'window_before_min': 5, 'window_after_min': 15}, pre
    assert pre['files'][0]['lines_in_window'] == 4, pre['files'][0]
    assert pre.get('stale') is not True
    print('OK  自定义窗口 5/15 生效，窗口内 4 行')

    # narrow window
    r = c.post(BASE + '/api/cases/%s/preprocess' % cid,
               json={'window_before_min': 1, 'window_after_min': 1})
    assert r.status_code == 200, r.text
    pre = r.json()['preprocess']
    assert pre['files'][0]['lines_in_window'] == 2, pre['files'][0]
    print('OK  自定义窄窗口 1/1 生效，窗口内 2 行')

    # invalid values
    for body in ({'window_before_min': 0}, {'window_after_min': 999},
                 {'window_before_min': 1.5}, {'window_before_min': 'abc'},
                 {'window_before_min': True}):
        r = c.post(BASE + '/api/cases/%s/preprocess' % cid, json=body)
        assert r.status_code == 400, (body, r.status_code, r.text)
    print('OK  非法时间窗参数 -> 400')

    # stale after adding a new attachment
    c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'b.log'},
           content=b'[18:47:22:000]2026-11-24 18:47:22 INFO extra\n',
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    case = c.get(BASE + '/api/cases/%s' % cid).json()
    assert (case.get('preprocess') or {}).get('stale') is True, case.get('preprocess')
    r = c.post(BASE + '/api/cases/%s/analyze' % cid, json={})
    assert r.status_code == 409, (r.status_code, r.text)
    print('OK  新增附件后预处理 stale，分析被 409 拒绝')

    r = c.post(BASE + '/api/cases/%s/preprocess' % cid)
    assert r.status_code == 200, r.text
    assert (r.json()['preprocess'].get('stale') is not True)
    r = c.post(BASE + '/api/cases/%s/analyze' % cid, json={})
    assert r.status_code == 200, r.text
    wait_idle(c, cid)
    print('OK  重预处理后可正常分析')

    # stale after changing event_time
    case = c.get(BASE + '/api/cases/%s' % cid).json()
    r = c.patch(BASE + '/api/cases/%s' % cid, json={
        'event_time': '2026-11-24 18:47:31', 'version': case.get('version'),
    })
    assert r.status_code == 200, r.text
    assert (r.json().get('preprocess') or {}).get('stale') is True
    assert c.post(BASE + '/api/cases/%s/analyze' % cid, json={}).status_code == 409
    print('OK  修改问题时间后 stale，分析被拒')

    # no lines in a deliberately shifted window
    cid2 = mk_case(c, suffix + 'b', event_time='2026-11-24 23:59:59')
    r = c.post(BASE + '/api/cases/%s/preprocess' % cid2)
    assert r.status_code == 400 and '时间窗' in r.text, (r.status_code, r.text)
    print('OK  无命中行时返回可读 400')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
