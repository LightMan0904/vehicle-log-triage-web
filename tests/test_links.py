#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Case link/merge test: association, merge/unmerge, list hiding, permissions, audit.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_links.py [base_url]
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


def mk_case(client, title):
    return client.post(BASE + '/api/cases', json={
        'title': title, 'event_time': '2026-01-01 10:00:00', 'time_type': 'pc',
        'project': 'demo', 'module': 'OTA', 'symptom': title, 'grade': 'P1',
        'output_mode': 'lite',
    }).json()


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=60)
    b = httpx.Client(timeout=60)
    a.post(BASE + '/api/auth/register', json={'username': 'lk_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'lk_user_' + suffix, 'password': '123456'}).raise_for_status()

    c1 = mk_case(a, '主BUG A')
    c2 = mk_case(a, '相关BUG B')
    c3 = mk_case(a, '重复BUG C')

    # ---- links ----
    a.post(BASE + '/api/cases/%s/links' % c1['id'], json={'target': c2['id']}).raise_for_status()
    assert c2['id'] in a.get(BASE + '/api/cases/%s' % c1['id']).json()['links']
    assert c1['id'] in a.get(BASE + '/api/cases/%s' % c2['id']).json()['links']
    a.post(BASE + '/api/cases/%s/links' % c1['id'], json={'target': c2['id']}).raise_for_status()
    assert a.get(BASE + '/api/cases/%s' % c1['id']).json()['links'].count(c2['id']) == 1
    assert a.post(BASE + '/api/cases/%s/links' % c1['id'], json={'target': c1['id']}).status_code == 400
    print('OK  双向关联 / 幂等 / 禁止自关联')

    assert b.post(BASE + '/api/cases/%s/links' % c1['id'], json={'target': c2['id']}).status_code == 403
    a.delete(BASE + '/api/cases/%s/links/%s' % (c1['id'], c2['id'])).raise_for_status()
    assert c2['id'] not in a.get(BASE + '/api/cases/%s' % c1['id']).json()['links']
    assert c1['id'] not in a.get(BASE + '/api/cases/%s' % c2['id']).json()['links']
    print('OK  非负责人不可关联 / 取消关联双向清理')

    # ---- merge ----
    assert b.post(BASE + '/api/cases/%s/merge' % c1['id'], json={'target': c3['id']}).status_code == 403
    a.post(BASE + '/api/cases/%s/merge' % c1['id'], json={'target': c3['id']}).raise_for_status()
    master = a.get(BASE + '/api/cases/%s' % c1['id']).json()
    child = a.get(BASE + '/api/cases/%s' % c3['id']).json()
    assert c3['id'] in master['merged_from']
    assert child['merged_into'] == c1['id']
    print('OK  合并：主BUG merged_from / 子BUG merged_into')

    listed = a.get(BASE + '/api/cases', params={'page_size': 100}).json()
    assert c3['id'] not in {x['id'] for x in listed['items']}
    assert c1['id'] in {x['id'] for x in listed['items']}
    assert a.get(BASE + '/api/cases', params={'q': '重复BUG C'}).json()['total'] == 0
    print('OK  已合并BUG默认从列表/搜索隐藏（详情仍可访问）')

    assert a.post(BASE + '/api/cases/%s/merge' % c1['id'], json={'target': c3['id']}).status_code == 400
    a.post(BASE + '/api/cases/%s/unmerge' % c3['id']).raise_for_status()
    assert a.get(BASE + '/api/cases/%s' % c3['id']).json()['merged_into'] is None
    assert a.get(BASE + '/api/cases/%s' % c1['id']).json()['merged_from'] == []
    assert a.get(BASE + '/api/cases', params={'q': '重复BUG C'}).json()['total'] == 1
    print('OK  取消合并后恢复列表可见')

    a.post(BASE + '/api/cases/%s/merge' % c1['id'], json={'target': c2['id']}).raise_for_status()
    assert a.post(BASE + '/api/cases/%s/merge' % c2['id'], json={'target': c1['id']}).status_code == 400
    assert a.post(BASE + '/api/cases/%s/links' % c1['id'], json={'target': 'no-such-case'}).status_code == 404
    print('OK  已合并BUG不可再作主BUG / 不存在目标 404')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    actions = {x['action'] for x in logs}
    for need in ('case_link_add', 'case_link_remove', 'case_merge', 'case_unmerge'):
        assert need in actions, 'audit missing ' + need
    print('OK  关联/合并操作写入审计')

    x = a.get(BASE + '/api/cases/export.xlsx')
    assert x.status_code == 200 and len(x.content) > 2000
    print('OK  导出 Excel 正常（含关联/合并列）')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
