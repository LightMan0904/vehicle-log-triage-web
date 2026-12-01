#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Manual result editing test: PATCH/revert, exports use the manual version, permissions.

Requirements: server running on a **fresh isolated data dir** (first user = admin),
with TRIAGE_SKILL_DIR pointing at the vehicle-log-triage skill.
Run:  python tests/test_result_edit.py [base_url]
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


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    a.post(BASE + '/api/auth/register', json={'username': 're_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 're_user_' + suffix, 'password': '123456'}).raise_for_status()

    case = mk_case(a, '改稿测试BUG ' + suffix)
    cid = case['id']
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
    assert c.get('result')

    manual = {
        'conclusion': '人工定稿结论：疑似 GBK 解析失败导致提示未展示',
        'suspected_mechanism': '人工补充：payload 解析异常后流程中断',
        'handoff': '人工交接单：请开发确认 GBK 分支',
        'next_steps': '补充成功对照日志\n确认版本是否必现',
    }
    assert b.patch(BASE + '/api/cases/%s/result' % cid, json=manual).status_code == 403
    r = a.patch(BASE + '/api/cases/%s/result' % cid, json=manual)
    assert r.status_code == 200, r.text
    c = a.get(BASE + '/api/cases/%s' % cid).json()
    assert c['manual_result']['conclusion'] == manual['conclusion']
    assert c['manual_result']['edited_by'] == 're_admin_' + suffix
    print('OK  人工改稿保存 / 非负责人 403')

    eff = a.get(BASE + '/api/cases/%s/result' % cid).json()
    assert eff['boundary']['conclusion'] == manual['conclusion']
    assert eff['next_steps'] == manual['next_steps'].split('\n')
    assert eff['_manual']['edited_by'] == 're_admin_' + suffix
    print('OK  生效结果接口返回人工定稿版本')

    md = a.get(BASE + '/api/cases/%s/report' % cid).text
    assert '人工改稿' in md and manual['conclusion'] in md and '补充成功对照日志' in md
    print('OK  导出 Markdown 使用人工定稿')

    csv = a.get(BASE + '/api/cases/%s/defect.csv' % cid).content.decode('utf-8-sig')
    assert manual['conclusion'] in csv
    print('OK  导出缺陷单 CSV 使用人工定稿')

    listed = a.get(BASE + '/api/cases', params={'q': '改稿测试'}).json()['items']
    assert listed and listed[0]['summary'] == manual['conclusion']
    print('OK  列表摘要使用人工定稿结论')

    x = a.get(BASE + '/api/cases/%s/report.xlsx' % cid)
    assert x.status_code == 200 and len(x.content) > 2000
    print('OK  六字段 xlsx 导出正常（含人工定稿）')

    # no-result case cannot be edited
    c2 = mk_case(a, '无结果BUG ' + suffix)
    assert a.patch(BASE + '/api/cases/%s/result' % c2['id'], json=manual).status_code == 400
    print('OK  无分析结果的BUG拒绝改稿（400）')

    assert a.delete(BASE + '/api/cases/%s/result/manual' % cid).status_code == 200
    c = a.get(BASE + '/api/cases/%s' % cid).json()
    assert not c.get('manual_result')
    md2 = a.get(BASE + '/api/cases/%s/report' % cid).text
    assert '人工改稿' not in md2
    print('OK  回退 AI 原稿生效')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    actions = {x['action'] for x in logs}
    assert 'case_result_edit' in actions and 'case_result_revert' in actions
    print('OK  改稿/回退写入审计')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
