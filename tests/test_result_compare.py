#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Result compare / adopt-history / export-source tests.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_result_compare.py [base_url]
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
        'project': 'demo', 'module': 'OTA', 'symptom': '0x55 GBK 解析失败', 'grade': 'P1',
        'output_mode': 'lite',
    }).json()


def run_analysis(client, cid):
    client.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'}).raise_for_status()
    for _ in range(40):
        time.sleep(0.5)
        c = client.get(BASE + '/api/cases/%s' % cid).json()
        if c['status'] in ('done', 'error'):
            break
    assert c['status'] == 'done', c.get('error')
    return c


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    a.post(BASE + '/api/auth/register', json={'username': 'cp_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'cp_user_' + suffix, 'password': '123456'}).raise_for_status()

    case = mk_case(a, '对照测试BUG ' + suffix)
    cid = case['id']
    log = ('[10:00:01:000]2026-01-01 10:00:00 INFO boot\n'
           '[10:00:02:000]2026-01-01 10:00:01 WARN payload parse fail msgId=0x55\n').encode()
    a.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'x.log'}, content=log,
           headers={'Content-Type': 'application/octet-stream'}).raise_for_status()
    a.post(BASE + '/api/cases/%s/preprocess' % cid).raise_for_status()
    a.post(BASE + '/api/me/settings', json={'mock': True}).raise_for_status()
    c = run_analysis(a, cid)
    ai_conclusion = (c['result'].get('boundary') or {}).get('conclusion', '')
    assert '演示模式' in ai_conclusion

    d = a.get(BASE + '/api/cases/%s/result/compare' % cid).json()
    assert d['has_manual'] is False and d['manual_meta'] is None
    assert d['ai']['conclusion'] == d['effective']['conclusion']
    print('OK  改稿前：对照接口显示 AI 原稿，无人工改动')

    manual = {'conclusion': '人工定稿结论 X', 'suspected_mechanism': '人工机制 Y',
              'handoff': '人工交接 Z', 'next_steps': '步骤一\n步骤二'}
    a.patch(BASE + '/api/cases/%s/result' % cid, json=manual).raise_for_status()
    d = a.get(BASE + '/api/cases/%s/result/compare' % cid).json()
    assert d['has_manual'] is True and d['manual_meta']['edited_by'] == 'cp_admin_' + suffix
    assert d['ai']['conclusion'] == ai_conclusion and d['effective']['conclusion'] == manual['conclusion']
    assert d['effective']['next_steps'] == '步骤一\n步骤二'
    print('OK  改稿后：AI 原稿与人工定稿分开返回，字段可对照')

    md = a.get(BASE + '/api/cases/%s/report' % cid).text
    md_ai = a.get(BASE + '/api/cases/%s/report' % cid, params={'source': 'ai'}).text
    assert manual['conclusion'] in md and manual['conclusion'] not in md_ai
    assert '演示模式' in md_ai and '结果来源：AI 草稿' in md_ai
    csv_ai = a.get(BASE + '/api/cases/%s/defect.csv' % cid, params={'source': 'ai'}).content.decode('utf-8-sig')
    csv_def = a.get(BASE + '/api/cases/%s/defect.csv' % cid).content.decode('utf-8-sig')
    assert manual['conclusion'] in csv_def and manual['conclusion'] not in csv_ai
    print('OK  导出 source=ai / 默认（人工定稿）可切换')

    assert b.get(BASE + '/api/cases/%s/result/compare' % cid).status_code == 403
    print('OK  无权限用户不能对照（403）')

    # second analysis, then adopt the first one
    c = run_analysis(a, cid)
    analyses = a.get(BASE + '/api/cases/%s/analyses' % cid).json()
    assert len(analyses) >= 2
    first_id = analyses[-1]['id']
    assert b.post(BASE + '/api/cases/%s/analyses/%s/adopt' % (cid, first_id)).status_code == 403
    a.post(BASE + '/api/cases/%s/analyses/%s/adopt' % (cid, first_id)).raise_for_status()
    c = a.get(BASE + '/api/cases/%s' % cid).json()
    assert not c.get('manual_result'), 'adopt should clear manual edits'
    assert any(e.get('type') == 'result_adopt' and e.get('analysis_id') == first_id for e in c.get('events') or [])
    d = a.get(BASE + '/api/cases/%s/result/compare' % cid).json()
    assert d['has_manual'] is False
    assert a.post(BASE + '/api/cases/%s/analyses/nope/adopt' % cid).status_code == 404
    print('OK  采用历史分析结果：清除人工稿 / 记录动态 / 404 保护 / 非负责人 403')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    actions = {x['action'] for x in logs}
    assert 'case_result_adopt' in actions
    print('OK  采用历史结果写入审计')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
