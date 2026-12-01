#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Notification rules / new triggers / dedupe / filter test.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_notify_rules.py [base_url]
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
        'project': 'demo', 'module': 'OTA', 'symptom': 'notify rules', 'grade': 'P1',
        'output_mode': 'lite',
    }).json()


def notif(client, type_=''):
    return client.get(BASE + '/api/notifications', params={'limit': 100, 'type': type_}).json()


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=60)
    name_b = 'nr_user_' + suffix
    a.post(BASE + '/api/auth/register', json={'username': 'nr_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': name_b, 'password': '123456'}).raise_for_status()

    assert b.get(BASE + '/api/admin/notify/rules').status_code == 403
    r = a.get(BASE + '/api/admin/notify/rules').json()
    assert len(r['events']) == 5
    assert all(r['rules']['inapp'].values()), r['rules']
    assert r['rules']['webhook']['assign'] is True and r['rules']['webhook']['comment'] is False
    print('OK  默认规则：站内全开；Webhook 仅指派/分析，评论/状态默认不推')

    c1 = mk_case(a, '通知规则BUG一 ' + suffix)
    cid = c1['id']

    # assign trigger
    a.post(BASE + '/api/cases/%s/assign' % cid, json={'assignee': name_b}).raise_for_status()
    nd = notif(b, 'assign')
    assert any('指派' in x['title'] for x in nd['items']), nd
    print('OK  指派 -> 被指派人收到站内通知')

    # comment trigger + dedupe (same case/type within 5 min)
    a.post(BASE + '/api/cases/%s/comments' % cid, json={'content': '第一条评论'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/comments' % cid, json={'content': '第二条评论'}).raise_for_status()
    comments = notif(b, 'comment')
    assert len(comments['items']) == 1, comments['items']
    print('OK  评论通知 + 5 分钟内同类去重（2 条评论只 1 条通知）')

    # status trigger (need a done case)
    log = ('[10:00:01:000]2026-01-01 10:00:00 INFO boot\n'
           '[10:00:02:000]2026-01-01 10:00:01 WARN payload parse fail msgId=0x55\n').encode()
    a.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'x.log'}, content=log,
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    a.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    a.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'}).raise_for_status()
    for _ in range(40):
        time.sleep(0.5)
        c = a.get(BASE + '/api/cases/%s' % cid).json()
        if c['status'] in ('done', 'error'):
            break
    assert c['status'] == 'done', c.get('error')
    a.post(BASE + '/api/cases/%s/status' % cid, json={'status': 'dev_confirm'}).raise_for_status()
    assert any(x['type'] == 'status' for x in notif(b)['items'])
    print('OK  状态变更 -> 负责人/指派人（非操作者）收到通知')

    # disable in-app assign, new case assign -> no notification
    a.post(BASE + '/api/admin/notify/rules', json={'inapp': {'assign': False}}).raise_for_status()
    c2 = mk_case(a, '通知规则BUG二 ' + suffix)
    before = len(notif(b, 'assign')['items'])
    a.post(BASE + '/api/cases/%s/assign' % c2['id'], json={'assignee': name_b}).raise_for_status()
    assert len(notif(b, 'assign')['items']) == before, 'in-app assign should be disabled'
    print('OK  关闭站内「被指派」后不再产生站内通知')

    # custom webhook rules persist
    a.post(BASE + '/api/admin/notify/rules', json={'inapp': {'assign': True}, 'webhook': {'comment': True}}).raise_for_status()
    rr = a.get(BASE + '/api/admin/notify/rules').json()['rules']
    assert rr['inapp']['assign'] is True and rr['webhook']['comment'] is True and rr['webhook']['status'] is False
    print('OK  通知规则保存/读取（站内+Webhook 开关矩阵）')

    # filter + single read
    nd = notif(b, 'assign')
    assert nd['items'] and all(x['type'] == 'assign' for x in nd['items'])
    unread_before = b.get(BASE + '/api/notifications').json()['unread']
    b.post(BASE + '/api/notifications/read', json={'ids': [nd['items'][0]['id']]}).raise_for_status()
    unread_after = b.get(BASE + '/api/notifications').json()['unread']
    assert unread_after == unread_before - 1, (unread_before, unread_after)
    print('OK  通知按类型筛选 / 单条标为已读')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    assert any(x['action'] == 'admin_notify_rules' for x in logs)
    print('OK  规则修改写入审计')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
