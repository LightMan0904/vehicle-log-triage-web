#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Attachment download + defect ticket CSV export test.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_export.py [base_url]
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
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    a.post(BASE + '/api/auth/register', json={'username': 'ex_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'ex_user_' + suffix, 'password': '123456'}).raise_for_status()

    c1 = a.post(BASE + '/api/cases', json={
        'title': 'OTA 升级不下载 ' + suffix, 'event_time': '2026-01-01 10:00:05',
        'time_type': 'pc', 'project': 'demo', 'module': 'OTA', 'version_text': 'SOC-1.0',
        'symptom': '平台下发 0x8108 后未下载，payload parse fail msgId=0x55',
        'grade': 'P1', 'output_mode': 'lite',
    }).json()
    c2 = a.post(BASE + '/api/cases', json={
        'title': '重复BUG ' + suffix, 'event_time': '2026-01-01 10:01:00',
        'time_type': 'pc', 'project': 'demo', 'module': 'OTA', 'symptom': '同问题重复记录',
        'grade': 'P2', 'output_mode': 'lite',
    }).json()
    cid = c1['id']

    payload = ('[10:00:01:000]2026-01-01 10:00:00 INFO boot\n'
               '[10:00:02:000]2026-01-01 10:00:01 WARN payload parse fail msgId=0x55\n').encode()
    a.post(BASE + '/api/cases/%s/upload' % cid, params={'name': 'demo.log'}, content=payload,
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

    # ---- attachment download ----
    r = a.get(BASE + '/api/cases/%s/files/download' % cid, params={'name': 'demo.log'})
    assert r.status_code == 200 and r.content == payload, (r.status_code, len(r.content))
    assert 'attachment' in r.headers.get('content-disposition', '')
    assert a.get(BASE + '/api/cases/%s/files/download' % cid, params={'name': 'nope.log'}).status_code == 404
    assert a.get(BASE + '/api/cases/%s/files/download' % cid, params={'name': '../x'}).status_code == 404
    assert b.get(BASE + '/api/cases/%s/files/download' % cid, params={'name': 'demo.log'}).status_code == 403
    print('OK  附件下载（内容一致 / 404 / 路径穿越拦截 / 无权限 403）')

    # ---- link + merge for defect fields ----
    a.post(BASE + '/api/cases/%s/links' % cid, json={'target': c2['id']}).raise_for_status()
    a.post(BASE + '/api/cases/%s/merge' % cid, json={'target': c2['id']}).raise_for_status()

    r = a.get(BASE + '/api/cases/%s/defect.csv' % cid)
    assert r.status_code == 200
    assert 'text/csv' in r.headers.get('content-type', '')
    text = r.content.decode('utf-8-sig')
    for need in ('标题', '现象描述', '定界结论', '关联BUG', '合并状态', '附件清单'):
        assert need in text, 'missing column ' + need
    assert 'OTA 升级不下载' in text and 'demo.log' in text
    assert c2['id'] in text and '含 1 个合并BUG' in text
    assert b.get(BASE + '/api/cases/%s/defect.csv' % cid).status_code == 403
    a.post(BASE + '/api/admin/projects/demo/members', json={'username': 'ex_user_' + suffix}).raise_for_status()
    assert b.get(BASE + '/api/cases/%s/defect.csv' % cid).status_code == 200
    assert b.get(BASE + '/api/cases/%s/files/download' % cid, params={'name': 'demo.log'}).status_code == 200
    print('OK  缺陷单 CSV（列/内容/关联/合并；可见性 403 => 成员 200）')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 200}).json()
    assert any(x['action'] == 'case_export_defect' for x in logs)
    print('OK  缺陷单导出写入审计')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
