#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Project workbench test: project list/overview aggregation + visibility.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_projects.py [base_url]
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


def mk_case(client, title, project, grade='P1'):
    return client.post(BASE + '/api/cases', json={
        'title': title, 'event_time': '2026-01-01 10:00:00', 'time_type': 'pc',
        'project': project, 'module': 'OTA', 'symptom': '0x55 GBK 解析失败', 'grade': grade,
        'output_mode': 'lite',
    }).json()


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=60)
    a.post(BASE + '/api/auth/register', json={'username': 'pj_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'pj_user_' + suffix, 'password': '123456'}).raise_for_status()

    c1 = mk_case(a, '项目BUG一 ' + suffix, 'demo')
    c2 = mk_case(a, '项目BUG二 ' + suffix, 'demo', 'P2')
    c3 = mk_case(a, '项目BUG三 ' + suffix, 'demo2')
    b1 = mk_case(b, 'B 的项目BUG ' + suffix, 'demo3')

    # one mock analysis on c2
    log = ('[10:00:01:000]2026-01-01 10:00:00 INFO boot\n'
           '[10:00:02:000]2026-01-01 10:00:01 WARN payload parse fail msgId=0x55\n').encode()
    a.post(BASE + '/api/cases/%s/upload' % c2['id'], params={'name': 'x.log'}, content=log,
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/preprocess' % c2['id']).raise_for_status()
    a.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    a.post(BASE + '/api/cases/%s/analyze' % c2['id'], json={'output_mode': 'lite'}).raise_for_status()
    for _ in range(40):
        time.sleep(0.5)
        c = a.get(BASE + '/api/cases/%s' % c2['id']).json()
        if c['status'] in ('done', 'error'):
            break
    assert c['status'] == 'done', c.get('error')

    a.post(BASE + '/api/knowledge', json={'title': 'demo 项目档案', 'project': 'demo', 'content': '状态机 0x55'}).raise_for_status()
    a.post(BASE + '/api/knowledge', json={'title': 'demo2 文档', 'project': 'demo2', 'content': '其它项目'}).raise_for_status()
    a.post(BASE + '/api/knowledge', json={'title': '通用文档', 'project': '', 'content': '通用'}).raise_for_status()

    projs = {x['name']: x['case_count'] for x in a.get(BASE + '/api/projects').json()['items']}
    assert projs.get('demo') == 2 and projs.get('demo2') == 1 and projs.get('demo3') == 1, projs
    print('OK  项目列表：按BUG聚合（demo=2 / demo2=1 / demo3=1）')

    d = a.get(BASE + '/api/projects/demo/overview').json()
    assert d['case_count'] == 2 and d['open_count'] == 2, d
    assert d['analyses_total'] == 1
    assert d['knowledge_docs'] == 1 and d['universal_docs'] == 1, (d['knowledge_docs'], d['universal_docs'])
    assert len(d['recent_cases']) == 2
    assert d['documents'][0]['title'] == 'demo 项目档案'
    assert sum(x['count'] for x in d['cases_by_grade']) == 2
    assert any(x['key'] == 'done' for x in d['cases_by_status'])
    print('OK  项目总览：BUG/分析/知识库/分级/状态聚合正确')

    pb = {x['name']: x['case_count'] for x in b.get(BASE + '/api/projects').json()['items']}
    assert pb.get('demo3') == 1 and 'demo' not in pb, pb
    assert b.get(BASE + '/api/projects/demo/overview').status_code == 404
    assert b.get(BASE + '/api/projects/none/overview').status_code == 404
    print('OK  可见性：普通用户只看到自己的项目，无权限项目 404')

    a.post(BASE + '/api/admin/projects/demo/members', json={'username': 'pj_user_' + suffix}).raise_for_status()
    pb = {x['name']: x['case_count'] for x in b.get(BASE + '/api/projects').json()['items']}
    assert pb.get('demo') == 2, pb
    db = b.get(BASE + '/api/projects/demo/overview').json()
    assert db['case_count'] == 2 and 'pj_admin_' + suffix in db['members']
    print('OK  加入项目成员后可见项目总览')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
