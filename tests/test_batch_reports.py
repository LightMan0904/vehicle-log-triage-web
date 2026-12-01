#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Batch reports ZIP test: per-case md + defect csv + manifest, source switch, visibility.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_batch_reports.py [base_url]
"""
import io
import json
import sys
import time
import uuid
import zipfile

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
    a.post(BASE + '/api/auth/register', json={'username': 'br_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'br_user_' + suffix, 'password': '123456'}).raise_for_status()

    c1 = mk_case(a, 'ZIP 报告BUG一 ' + suffix)
    c2 = mk_case(a, 'ZIP 报告BUG二 ' + suffix)
    cid = c1['id']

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
    manual = 'ZIP 人工定稿结论 Z'
    a.patch(BASE + '/api/cases/%s/result' % cid, json={'conclusion': manual}).raise_for_status()

    ids = ','.join([cid, c2['id'], 'no-such-case'])
    r = a.get(BASE + '/api/batch/reports.zip', params={'ids': ids})
    assert r.status_code == 200 and 'zip' in r.headers.get('content-type', '')
    assert '.zip' in r.headers.get('content-disposition', '')
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    assert 'manifest.json' in names
    assert ('reports/%s-report.md' % cid) in names and ('defects/%s-defect.csv' % cid) in names
    assert ('reports/%s-report.md' % c2['id']) in names
    manifest = json.loads(z.read('manifest.json'))
    assert manifest['count'] == 2 and manifest['source'] == 'effective'
    assert any(x['id'] == 'no-such-case' for x in manifest['skipped'])
    assert any(x['id'] == cid and x['manual_edited'] for x in manifest['items'])
    md = z.read('reports/%s-report.md' % cid).decode('utf-8')
    csv_text = z.read('defects/%s-defect.csv' % cid).decode('utf-8-sig')
    assert manual in md and manual in csv_text
    print('OK  批量报告 ZIP：2 份报告 + 2 份缺陷单 + manifest，缺失BUG进 skipped')

    r_ai = a.get(BASE + '/api/batch/reports.zip', params={'ids': cid, 'source': 'ai'})
    z_ai = zipfile.ZipFile(io.BytesIO(r_ai.content))
    md_ai = z_ai.read('reports/%s-report.md' % cid).decode('utf-8')
    assert manual not in md_ai and 'AI 草稿' in md_ai
    print('OK  source=ai 导出 AI 原稿（不含人工定稿）')

    rb = b.get(BASE + '/api/batch/reports.zip', params={'ids': cid})
    assert rb.status_code == 200
    zb = zipfile.ZipFile(io.BytesIO(rb.content))
    mb = json.loads(zb.read('manifest.json'))
    assert mb['count'] == 0 and mb['skipped'][0]['reason'] == '无权限'
    print('OK  无权限BUG被跳过（manifest 记录原因）')

    assert a.get(BASE + '/api/batch/reports.zip', params={'ids': ''}).status_code == 400
    print('OK  未选择BUG返回 400')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    assert any(x['action'] == 'case_report_batch_export' for x in logs)
    print('OK  批量报告导出写入审计')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
