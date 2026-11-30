#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Similar-case ranking test: case detail endpoint, create-page preview, visibility.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_similar.py [base_url]
"""
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8766').rstrip('/')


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


def mk_case(client, title, symptom, project, module):
    return client.post(BASE + '/api/cases', json={
        'title': title, 'event_time': '2026-01-01 10:00:05', 'time_type': 'pc',
        'project': project, 'module': module, 'symptom': symptom, 'grade': 'P1',
        'output_mode': 'lite',
    }).json()


def main():
    health = wait_health()
    assert health.get('version', '').startswith('0.5.2'), health

    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=60)
    b = httpx.Client(timeout=60)
    a.post(BASE + '/api/auth/register', json={'username': 'sim_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'sim_user_' + suffix, 'password': '123456'}).raise_for_status()

    c1 = mk_case(a, 'OTA 强制升级不下载',
                 '平台下发 0x8108 强制升级任务，智慧屏未开始下载；payload parse fail msgId=0x55，疑似 GBK 解析失败',
                 'demo', 'OTA')
    c2 = mk_case(a, 'OTA 下载失败 0x55 GBK 解析异常',
                 'ota 下载没有开始，日志 payload parse fail msgId=0x55 gbk invalid',
                 'demo', 'OTA')
    c3 = mk_case(a, '蓝牙连接断开',
                 '手机蓝牙配对后 30 秒断开，重连失败',
                 'demo', 'BT')

    r = a.get(BASE + '/api/cases/%s/similar' % c1['id']).json()
    items = r['items']
    assert items, items
    assert items[0]['id'] == c2['id'], [x['title'] for x in items]
    assert all(x['id'] != c1['id'] for x in items)
    assert items[0]['similarity'] > 0 and items[0]['matched']
    assert all(x['id'] != c3['id'] for x in items), 'unrelated case should not match'
    print('OK  案件详情相似案件：Top1 = 0x55/GBK 相关案件（%s%%，匹配 %s）'
          % (items[0]['similarity'], items[0]['matched'][:3]))

    r = a.post(BASE + '/api/similar', json={
        'title': '升级包不下载', 'project': 'demo', 'module': 'OTA',
        'symptom': '平台下发升级任务后下载没有开始，0x55 gbk 解析失败',
    }).json()['items']
    assert {x['id'] for x in r} >= {c1['id'], c2['id']}, r
    print('OK  新建页查重：命中 %d 个历史案件' % len(r))

    rb = b.post(BASE + '/api/similar', json={'title': 'OTA 0x55 GBK', 'symptom': 'payload parse fail'}).json()['items']
    assert rb == [], rb
    assert b.get(BASE + '/api/cases/%s/similar' % c1['id']).status_code == 403
    print('OK  无权限案件不可查询相似 / 非成员查重为空')

    a.post(BASE + '/api/admin/projects/demo/members', json={'username': 'sim_user_' + suffix}).raise_for_status()
    rb = b.post(BASE + '/api/similar', json={'title': 'OTA 0x55 GBK', 'symptom': 'payload parse fail'}).json()['items']
    assert rb, 'project member should see project cases'
    print('OK  可见性：加入项目后可查重（%d 条）' % len(rb))

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
