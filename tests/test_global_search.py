#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Global search test: cases / knowledge docs / attachment names + visibility.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_global_search.py [base_url]
"""
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8766').rstrip('/')
KEY = 'ZQX'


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


def mk_case(client, title, project):
    return client.post(BASE + '/api/cases', json={
        'title': title, 'event_time': '2026-01-01 10:00:00', 'time_type': 'pc',
        'project': project, 'module': 'OTA', 'symptom': KEY + ' 设备不下载升级包', 'grade': 'P1',
        'output_mode': 'lite',
    }).json()


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=60)
    b = httpx.Client(timeout=60)
    a.post(BASE + '/api/auth/register', json={'username': 'gs_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'gs_user_' + suffix, 'password': '123456'}).raise_for_status()

    c1 = mk_case(a, KEY + ' 全局搜索BUG ' + suffix, 'demo')
    a.post(BASE + '/api/cases/%s/upload' % c1['id'], params={'name': 'zqx_log_1.log'},
           content=b'line1\nline2\n', headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/upload' % c1['id'], params={'name': 'other.log'},
           content=b'line1\n', headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/knowledge', json={'title': KEY + ' 协议说明', 'project': 'demo',
                                         'content': KEY + ' 报文解析与状态机说明'}).raise_for_status()

    d = a.get(BASE + '/api/search', params={'q': KEY}).json()
    assert d['total']['cases'] >= 1 and d['total']['documents'] >= 1 and d['total']['files'] >= 1, d['total']
    assert any(x['id'] == c1['id'] for x in d['cases'])
    assert any('zqx_log_1.log' == x['name'] for x in d['files'])
    assert any(KEY in x['title'] for x in d['documents'])
    print('OK  管理员搜索：BUG / 文档 / 附件名 均命中')

    d = a.get(BASE + '/api/search', params={'q': 'zqx_log'}).json()
    assert all('zqx_log' in x['name'].lower() for x in d['files']) and d['files']
    print('OK  按附件名搜索（忽略大小写）')

    db = b.get(BASE + '/api/search', params={'q': KEY}).json()
    assert db['total']['cases'] == 0 and db['total']['files'] == 0
    assert db['total']['documents'] >= 1, '知识库文档对所有登录用户可见'
    print('OK  普通用户：无权限BUG/附件不出现；知识库文档可搜')

    bcase = mk_case(b, KEY + ' B 的BUG ' + suffix, 'demo3')
    db = b.get(BASE + '/api/search', params={'q': KEY}).json()
    assert any(x['id'] == bcase['id'] for x in db['cases'])
    assert not any(x['id'] == c1['id'] for x in db['cases'])
    print('OK  普通用户只搜到自己BUG')

    a.post(BASE + '/api/admin/projects/demo/members', json={'username': 'gs_user_' + suffix}).raise_for_status()
    db = b.get(BASE + '/api/search', params={'q': KEY}).json()
    assert any(x['id'] == c1['id'] for x in db['cases'])
    assert any(x['name'] == 'zqx_log_1.log' for x in db['files'])
    print('OK  加入项目成员后可搜到项目BUG与附件')

    assert a.get(BASE + '/api/search', params={'q': ''}).status_code == 400
    d = a.get(BASE + '/api/search', params={'q': KEY, 'limit': 1}).json()
    assert len(d['cases']) <= 1 and d['total']['cases'] >= 1
    d = a.get(BASE + '/api/search', params={'q': 'no-such-keyword-xyz'}).json()
    assert not d['cases'] and not d['documents'] and not d['files']
    print('OK  空关键词 400 / limit 生效 / 无结果为空')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
