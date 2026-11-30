#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stats dashboard test: counts, visibility, analysis metrics, knowledge refs.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_stats.py [base_url]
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


def main():
    health = wait_health()
    assert health.get('version', '').startswith('0.5.1'), health

    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    a.post(BASE + '/api/auth/register', json={'username': 'st_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'st_user_' + suffix, 'password': '123456'}).raise_for_status()

    a.post(BASE + '/api/knowledge', json={
        'title': '统计用知识文档', 'project': 'demo', 'doc_type': 'other',
        'content': '0x55 提示报文 GBK 解析失败 与 升级状态机 state 23 说明',
    }).raise_for_status()

    ids = []
    for i in range(3):
        case = a.post(BASE + '/api/cases', json={
            'title': 'stats case %d %s' % (i, suffix),
            'event_time': '2026-01-01 10:00:0%d' % i, 'time_type': 'pc',
            'project': 'demo', 'module': 'OTA', 'symptom': '0x55 GBK 解析 升级',
            'grade': 'P1' if i < 2 else 'P2', 'output_mode': 'lite',
        }).json()
        ids.append(case['id'])

    # one successful mock analysis (with knowledge)
    log = '\n'.join(['[10:00:01:000]2026-01-01 10:00:00 INFO boot',
                     '[10:00:02:000]2026-01-01 10:00:01 WARN payload parse fail msgId=0x55'])
    a.post(BASE + '/api/cases/%s/upload' % ids[0], params={'name': 'x.log'},
           content=log.encode(), headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/preprocess' % ids[0]).raise_for_status()
    a.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    a.post(BASE + '/api/cases/%s/analyze' % ids[0], json={'output_mode': 'lite'}).raise_for_status()
    for _ in range(40):
        time.sleep(0.5)
        c = a.get(BASE + '/api/cases/%s' % ids[0]).json()
        if c['status'] in ('done', 'error'):
            break
    assert c['status'] == 'done', c.get('error')

    s = a.get(BASE + '/api/stats', params={'days': 30}).json()
    assert s['cases_total'] == 3, s
    assert s['analyses_total'] == 1 and s['analyses_done'] == 1, s
    assert s['ai_success_rate'] == 100.0
    assert s['knowledge_docs'] == 1 and s['analyses_with_knowledge'] == 1, s
    assert len(s['daily']) == 30 and sum(x['cases'] for x in s['daily']) == 3
    assert any(x['key'] == 'done' and x['count'] == 1 for x in s['cases_by_status'])
    assert any(x['key'] == 'P2' and x['count'] == 1 for x in s['cases_by_grade'])
    assert any(x['key'] == 'demo' and x['count'] == 3 for x in s['cases_by_project'])
    print('OK  管理员统计：案件 3 / 分析 1 / 成功率 100%% / 知识库引用 1')

    s7 = a.get(BASE + '/api/stats', params={'days': 7}).json()
    assert s7['cases_total'] == 3 and len(s7['daily']) == 7
    s_all = a.get(BASE + '/api/stats', params={'days': 0}).json()
    assert s_all['cases_total'] == 3 and len(s_all['daily']) == 14
    print('OK  时间范围筛选（7 天 / 全部）')

    sb = b.get(BASE + '/api/stats', params={'days': 30}).json()
    assert sb['cases_total'] == 0 and sb['analyses_total'] == 0
    print('OK  非项目成员只看到自己的统计（0）')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
