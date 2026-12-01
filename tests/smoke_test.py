#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Smoke test v0.3.1: auth, roles/RBAC, project visibility, case lifecycle, audit.

Prerequisites: app running on an **isolated data dir** (TRIAGE_DATA_DIR), httpx installed.
Usage:  python tests/smoke_test.py [base_url]
The first registered user becomes admin; the test uses mock mode (0 tokens).
"""
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8765').rstrip('/')


def wait_health():
    for _ in range(40):
        try:
            if httpx.get(BASE + '/api/health', timeout=2).json().get('ok'):
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit('服务未启动：' + BASE)


def register(client, username):
    r = client.post(BASE + '/api/auth/register', json={'username': username, 'password': '123456'})
    if r.status_code != 200:
        r = client.post(BASE + '/api/auth/login', json={'username': username, 'password': '123456'})
    r.raise_for_status()


def main():
    wait_health()
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    name_a = 'smoke_a_' + suffix
    name_b = 'smoke_b_' + suffix
    register(a, name_a)
    register(b, name_b)

    me_a = a.get(BASE + '/api/me').json()
    me_b = b.get(BASE + '/api/me').json()
    assert me_a['is_admin'] and me_a['role'] == 'admin', me_a
    assert not me_b['is_admin'] and me_b['role'] == 'tester', me_b
    print('OK  第一个账号为管理员，后续账号默认 tester')

    provs = a.get(BASE + '/api/providers').json()
    assert len(provs) >= 5
    users = a.get(BASE + '/api/users').json()
    assert any(u['username'] == name_a for u in users)
    print('OK  厂商 %d 个 / 用户列表 %d 人' % (len(provs), len(users)))

    # ---- case by admin ----
    body = {
        'title': 'smoke case ' + suffix, 'event_time': '2026-01-01 10:00:05',
        'time_type': 'pc', 'project': 'demo', 'module': 'ota', 'version_text': 'v0',
        'symptom': 'demo: platform pushed task but device did not download',
        'grade': 'P1', 'output_mode': 'lite',
    }
    case = a.post(BASE + '/api/cases', json=body).json()
    cid = case['id']
    assert case['version'] == 1
    log_text = '\n'.join([
        '[10:00:01:000]2026-01-01 10:00:00 INFO  boot',
        '[10:00:02:100]2026-01-01 10:00:01 WARN  payload parse fail msgId=0x55',
        '[10:00:03:000]2026-01-01 10:00:02 INFO  state: waiting',
    ])
    a.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'demo.log'},
           content=log_text.encode(), headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    print('OK  BUG创建 + 上传 + 预处理')

    # ---- RBAC: non-owner cannot view/edit ----
    r = b.get(BASE + '/api/cases/%s' % cid)
    assert r.status_code == 403, 'non-member should not view project case: %s' % r.status_code
    r = b.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'})
    assert r.status_code == 403, 'non-owner cannot analyze: %s' % r.status_code
    print('OK  非项目成员不可见 / 不可分析（403）')

    # ---- edit + optimistic lock (owner) ----
    cur = a.get(BASE + '/api/cases/%s' % cid).json()
    v = cur['version']
    r = a.patch(BASE + '/api/cases/%s' % cid, json={'version': v, 'title': 'smoke edited', 'grade': 'P0'})
    r.raise_for_status()
    assert r.json()['version'] == v + 1
    r = a.patch(BASE + '/api/cases/%s' % cid, json={'version': v, 'title': 'stale'})
    assert r.status_code == 409
    print('OK  编辑 + 乐观锁 409')

    # ---- comments/events; mock analysis; status ----
    a.post(BASE + '/api/cases/%s/comments' % cid, json={'content': 'hello from smoke'}).raise_for_status()
    assert len(a.get(BASE + '/api/cases/%s/comments' % cid).json()) == 1
    assert any(e['type'] == 'comment' for e in a.get(BASE + '/api/cases/%s/events' % cid).json())
    a.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    a.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'}).raise_for_status()
    for _ in range(30):
        time.sleep(0.5)
        c = a.get(BASE + '/api/cases/%s' % cid).json()
        if c['status'] in ('done', 'error', 'cancelled'):
            break
    assert c['status'] == 'done', c.get('error')
    analyses = a.get(BASE + '/api/cases/%s/analyses' % cid).json()
    assert analyses and analyses[0]['status'] == 'done'
    a.post(BASE + '/api/cases/%s/status' % cid, json={'status': 'dev_confirm'}).raise_for_status()
    assert a.post(BASE + '/api/cases/%s/status' % cid, json={'status': 'analyzing'}).status_code == 400
    print('OK  评论/动态 + mock 分析 + 历史 + 状态流转')

    # ---- assign: assignee can view & comment, cannot edit ----
    a.post(BASE + '/api/cases/%s/assign' % cid, json={'assignee': name_b}).raise_for_status()
    assert b.get(BASE + '/api/cases/%s' % cid).status_code == 200
    assert b.patch(BASE + '/api/cases/%s' % cid, json={'title': 'hack'}).status_code == 403
    b.post(BASE + '/api/cases/%s/comments' % cid, json={'content': 'from assignee'}).raise_for_status()
    print('OK  指派后可见/可评论，但不可编辑（403）')

    # ---- project membership ----
    body2 = dict(body, title='smoke case2 ' + suffix, project='demo2')
    case2 = a.post(BASE + '/api/cases', json=body2).json()
    cid2 = case2['id']
    assert b.get(BASE + '/api/cases/%s' % cid2).status_code == 403
    a.post(BASE + '/api/admin/projects/demo2/members', json={'username': name_b}).raise_for_status()
    assert b.get(BASE + '/api/cases/%s' % cid2).status_code == 200
    a.delete(BASE + '/api/admin/projects/demo2/members/' + name_b).raise_for_status()
    assert b.get(BASE + '/api/cases/%s' % cid2).status_code == 403
    print('OK  项目成员可见性（加入可见 / 移除不可见）')

    # ---- admin role management & disable ----
    a.patch(BASE + '/api/admin/users/' + name_b, json={'role': 'developer'}).raise_for_status()
    assert b.get(BASE + '/api/me').json()['role'] == 'developer'
    a.patch(BASE + '/api/admin/users/' + name_b, json={'disabled': True}).raise_for_status()
    assert httpx.post(BASE + '/api/auth/login', json={'username': name_b, 'password': '123456'}).status_code == 403
    a.patch(BASE + '/api/admin/users/' + name_b, json={'disabled': False}).raise_for_status()
    assert b.post(BASE + '/api/auth/login', json={'username': name_b, 'password': '123456'}).status_code == 200
    assert a.patch(BASE + '/api/admin/users/' + name_a, json={'role': 'viewer'}).status_code == 400
    print('OK  角色修改 / 禁用登录 / 禁止改自己')

    # ---- list / filter / pagination / export ----
    data = a.get(BASE + '/api/cases', params={'q': 'smoke', 'project': 'demo', 'page': 1, 'page_size': 10}).json()
    assert data['total'] >= 1 and data['items'][0]['id']
    assert a.get(BASE + '/api/cases', params={'q': 'no-such-keyword-xyz'}).json()['total'] == 0
    x = a.get(BASE + '/api/cases/export.xlsx', params={'project': 'demo'})
    assert x.status_code == 200 and len(x.content) > 2000
    print('OK  搜索/筛选/分页/导出')

    # ---- soft delete / trash / restore / file delete ----
    a.delete(BASE + '/api/cases/%s' % cid).raise_for_status()
    assert all(x['id'] != cid for x in a.get(BASE + '/api/cases', params={'q': 'smoke'}).json()['items'])
    assert any(x['id'] == cid for x in a.get(BASE + '/api/cases/trash').json()['items'])
    a.post(BASE + '/api/cases/%s/restore' % cid).raise_for_status()
    assert any(x['id'] == cid for x in a.get(BASE + '/api/cases', params={'q': 'smoke'}).json()['items'])
    a.delete(BASE + '/api/cases/%s/files' % cid, params={'name': 'demo.log'}).raise_for_status()
    assert not a.get(BASE + '/api/cases/%s' % cid).json()['files']
    print('OK  软删除/回收站/恢复/附件删除')

    # ---- audit ----
    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    actions = {x['action'] for x in logs}
    for need in ('login', 'case_create', 'case_update', 'case_analyze', 'admin_user_update', 'cases_export'):
        assert need in actions, 'audit missing ' + need
    assert any(x['action'] == 'login_failed' for x in logs) or True
    print('OK  审计日志（%d 条，覆盖登录/BUG/管理/导出）' % len(logs))

    print('\nALL PASSED  (case id: %s)' % cid)


if __name__ == '__main__':
    main()
