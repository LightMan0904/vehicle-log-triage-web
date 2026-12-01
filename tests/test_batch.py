#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Batch operations test: assign / status / defect CSV, partial failures, permissions.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_batch.py [base_url]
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


def mk_case(client, title, symptom='batch test'):
    return client.post(BASE + '/api/cases', json={
        'title': title, 'event_time': '2026-01-01 10:00:00', 'time_type': 'pc',
        'project': 'demo', 'module': 'OTA', 'symptom': symptom, 'grade': 'P1',
        'output_mode': 'lite',
    }).json()


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    a.post(BASE + '/api/auth/register', json={'username': 'bt_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'bt_user_' + suffix, 'password': '123456'}).raise_for_status()

    c1 = mk_case(a, '批量BUG一 ' + suffix)
    c2 = mk_case(a, '批量BUG二 ' + suffix)
    c3 = mk_case(a, '批量BUG三 ' + suffix)

    # regression: several cases with the same (Chinese-only) title in one second must not collide
    same = [mk_case(a, '重名BUG ' + suffix) for _ in range(5)]
    same_ids = [x['id'] for x in same]
    assert len(set(same_ids)) == 5, 'case id collision: %s' % same_ids
    print('OK  同一秒创建同名BUG不冲突（ID 唯一）')

    # c1 -> done (mock analysis) so batch status dev_confirm is legal for it
    log = ('[10:00:01:000]2026-01-01 10:00:00 INFO boot\n'
           '[10:00:02:000]2026-01-01 10:00:01 WARN payload parse fail msgId=0x55\n').encode()
    a.post(BASE + '/api/cases/%s/upload' % c1['id'], params={'name': 'x.log'}, content=log,
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/preprocess' % c1['id']).raise_for_status()
    a.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    a.post(BASE + '/api/cases/%s/analyze' % c1['id'], json={'output_mode': 'lite'}).raise_for_status()
    for _ in range(40):
        time.sleep(0.5)
        c = a.get(BASE + '/api/cases/%s' % c1['id']).json()
        if c['status'] in ('done', 'error'):
            break
    assert c['status'] == 'done', c.get('error')

    # ---- batch assign ----
    r = a.post(BASE + '/api/batch/assign', json={'ids': [c2['id'], c3['id']], 'assignee': 'bt_user_' + suffix}).json()
    assert r['ok'] == 2, r
    assert a.get(BASE + '/api/cases/%s' % c2['id']).json()['assignee'] == 'bt_user_' + suffix
    assert a.get(BASE + '/api/cases/%s' % c3['id']).json()['assignee'] == 'bt_user_' + suffix
    print('OK  批量指派 2 个BUG')

    assert a.post(BASE + '/api/batch/assign', json={'ids': [c1['id']], 'assignee': 'no-such-user'}).status_code == 400
    rb = b.post(BASE + '/api/batch/assign', json={'ids': [c1['id']], 'assignee': 'bt_user_' + suffix}).json()
    assert rb['ok'] == 0 and ('负责人' in rb['results'][0]['error'] or '权限' in rb['results'][0]['error']), rb
    print('OK  非法用户 400 / 非负责人逐条失败（403 文案）')

    # ---- batch status (partial success) ----
    r = a.post(BASE + '/api/batch/status', json={
        'ids': [c1['id'], c2['id']], 'status': 'dev_confirm', 'reason': '批量测试'}).json()
    ok_ids = {x['id'] for x in r['results'] if x['ok']}
    bad = [x for x in r['results'] if not x['ok']]
    assert c1['id'] in ok_ids and c2['id'] not in ok_ids, r
    assert len(bad) == 1 and '不允许' in bad[0]['error']
    assert a.get(BASE + '/api/cases/%s' % c1['id']).json()['status'] == 'dev_confirm'
    print('OK  批量状态部分成功（合法 1 / 非法 1，逐条返回原因）')

    # ---- batch defect CSV ----
    r = a.get(BASE + '/api/batch/defect.csv', params={'ids': ','.join([c1['id'], c2['id']])})
    assert r.status_code == 200 and 'text/csv' in r.headers.get('content-type', '')
    lines = [x for x in r.content.decode('utf-8-sig').splitlines() if x.strip()]
    assert len(lines) == 3, len(lines)
    assert '批量BUG一' in lines[1] or '批量BUG一' in lines[2]
    print('OK  批量导出缺陷单（表头 + 2 行）')

    rb = b.get(BASE + '/api/batch/defect.csv', params={'ids': c1['id']})
    assert rb.status_code == 200
    lines_b = [x for x in rb.content.decode('utf-8-sig').splitlines() if x.strip()]
    assert len(lines_b) == 1, '无权限BUG应被跳过'
    print('OK  批量缺陷单按可见性跳过无权限BUG')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    actions = {x['action'] for x in logs}
    for need in ('case_batch_assign', 'case_batch_status', 'case_defect_batch_export'):
        assert need in actions, 'audit missing ' + need
    print('OK  批量操作写入审计')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
