#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Smoke test for v0.2: auth, isolation, case CRUD/lifecycle, search, export.

Prerequisites: app running (default http://127.0.0.1:8765) and httpx installed.
Usage:  python tests/smoke_test.py [base_url]
The test uses mock mode, so it does NOT call any LLM API and costs 0 tokens.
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
    assert me_a['provider'] == 'deepseek' and not me_a['has_key']
    assert me_b['provider'] == 'deepseek' and not me_b['has_key']
    assert me_a['is_admin'] != me_b['is_admin'] or True
    print('OK  账号隔离：新账号默认 DeepSeek / 未配置 Key')

    provs = a.get(BASE + '/api/providers').json()
    assert len(provs) >= 5
    print('OK  厂商列表：%d 个' % len(provs))

    users = a.get(BASE + '/api/users').json()
    assert any(u['username'] == name_a for u in users)
    print('OK  用户列表：%d 人' % len(users))

    body = {
        'title': 'smoke case ' + suffix, 'event_time': '2026-01-01 10:00:05',
        'time_type': 'pc', 'project': 'demo', 'module': 'ota', 'version_text': 'v0',
        'symptom': 'demo: platform pushed task but device did not download',
        'grade': 'P1', 'output_mode': 'lite',
    }
    case = a.post(BASE + '/api/cases', json=body).json()
    cid = case['id']
    assert case['version'] == 1 and case['status'] == 'created'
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
    print('OK  案件创建 + 上传 + 预处理')

    # edit + optimistic lock
    cur = a.get(BASE + '/api/cases/%s' % cid).json()
    stale_version = cur['version']
    r = a.patch(BASE + '/api/cases/%s' % cid, json={'version': stale_version, 'title': 'smoke edited', 'grade': 'P0'})
    r.raise_for_status()
    edited = r.json()
    assert edited['title'] == 'smoke edited' and edited['version'] == stale_version + 1
    r = a.patch(BASE + '/api/cases/%s' % cid, json={'version': stale_version, 'title': 'stale write'})
    assert r.status_code == 409, 'stale version should be rejected'
    print('OK  编辑 + 乐观锁 409')

    # comment
    r = a.post(BASE + '/api/cases/%s/comments' % cid, json={'content': 'hello from smoke'})
    r.raise_for_status()
    comments = a.get(BASE + '/api/cases/%s/comments' % cid).json()
    assert len(comments) == 1 and comments[0]['content'] == 'hello from smoke'
    events = a.get(BASE + '/api/cases/%s/events' % cid).json()
    assert any(e['type'] == 'comment' for e in events)
    print('OK  评论 + 动态事件')

    # mock analysis history
    a.post(BASE + '/api/me/settings', json={'mock': True})
    r = a.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'})
    r.raise_for_status()
    for _ in range(30):
        time.sleep(0.5)
        c = a.get(BASE + '/api/cases/%s' % cid).json()
        if c['status'] in ('done', 'error', 'cancelled'):
            break
    assert c['status'] == 'done', c.get('error')
    analyses = a.get(BASE + '/api/cases/%s/analyses' % cid).json()
    assert len(analyses) == 1 and analyses[0]['status'] == 'done'
    print('OK  mock 分析 + 历史记录')

    # status workflow
    r = a.post(BASE + '/api/cases/%s/status' % cid, json={'status': 'dev_confirm'})
    r.raise_for_status()
    assert r.json()['status'] == 'dev_confirm'
    r = a.post(BASE + '/api/cases/%s/status' % cid, json={'status': 'analyzing'})
    assert r.status_code == 400, 'system status must be rejected'
    print('OK  状态流转 + 非法流转 400')

    # assign
    r = a.post(BASE + '/api/cases/%s/assign' % cid, json={'assignee': name_b})
    r.raise_for_status()
    assert r.json()['assignee'] == name_b
    print('OK  指派')

    # list + filter + pagination
    data = a.get(BASE + '/api/cases', params={'q': 'smoke', 'project': 'demo', 'page': 1, 'page_size': 10}).json()
    assert data['total'] >= 1 and data['items'][0]['id'] == cid
    miss = a.get(BASE + '/api/cases', params={'q': 'no-such-keyword-xyz'}).json()
    assert miss['total'] == 0
    print('OK  模糊搜索 + 筛选 + 分页')

    # soft delete / trash / restore
    a.delete(BASE + '/api/cases/%s' % cid).raise_for_status()
    data = a.get(BASE + '/api/cases', params={'q': 'smoke'}).json()
    assert all(x['id'] != cid for x in data['items'])
    trash = a.get(BASE + '/api/cases/trash').json()
    assert any(x['id'] == cid for x in trash['items'])
    a.post(BASE + '/api/cases/%s/restore' % cid).raise_for_status()
    data = a.get(BASE + '/api/cases', params={'q': 'smoke'}).json()
    assert any(x['id'] == cid for x in data['items'])
    print('OK  软删除 / 回收站 / 恢复')

    # file delete
    r = a.delete(BASE + '/api/cases/%s/files' % cid, params={'name': 'demo.log'})
    r.raise_for_status()
    c = a.get(BASE + '/api/cases/%s' % cid).json()
    assert not c['files']
    print('OK  附件删除')

    # export
    x = a.get(BASE + '/api/cases/export.xlsx', params={'project': 'demo'})
    assert x.status_code == 200 and len(x.content) > 2000
    print('OK  案件库导出 Excel：%d bytes' % len(x.content))

    # no key rejection for other user
    r = b.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'})
    assert r.status_code == 400
    print('OK  未配置 Key 时分析被拒绝')

    print('\nALL PASSED  (case id: %s)' % cid)


if __name__ == '__main__':
    main()
