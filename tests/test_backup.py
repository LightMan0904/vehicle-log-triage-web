#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backup / restore test: zip validity, sha256, restore, safety backup, permissions.

Requirements: server running on a **fresh isolated data dir** (first user = admin).
Run:  python tests/test_backup.py [base_url]
"""
import hashlib
import io
import json
import os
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
        'project': 'demo', 'module': 'OTA', 'symptom': 'backup test', 'grade': 'P1',
        'output_mode': 'lite',
    }).json()


def main():
    health = wait_health()
    assert health.get('version'), health
    suffix = uuid.uuid4().hex[:6]
    a = httpx.Client(timeout=120)
    b = httpx.Client(timeout=120)
    a.post(BASE + '/api/auth/register', json={'username': 'bk_admin_' + suffix, 'password': '123456'}).raise_for_status()
    b.post(BASE + '/api/auth/register', json={'username': 'bk_user_' + suffix, 'password': '123456'}).raise_for_status()

    c1 = mk_case(a, '备份前BUG ' + suffix)
    a.post(BASE + '/api/knowledge', json={'title': '备份文档', 'project': 'demo',
                                          'content': '备份恢复测试文档 0x55'}).raise_for_status()

    r = a.get(BASE + '/api/admin/backup')
    assert r.status_code == 200 and 'zip' in r.headers.get('content-type', '')
    backup_bytes = r.content
    assert len(backup_bytes) > 500
    with zipfile.ZipFile(io.BytesIO(backup_bytes)) as z:
        names = set(z.namelist())
        assert {'triage.db', 'manifest.json'} <= names, names
        manifest = json.loads(z.read('manifest.json'))
        db_bytes = z.read('triage.db')
    assert hashlib.sha256(db_bytes).hexdigest() == manifest['db_sha256']
    assert manifest['counts']['cases'] == 1 and manifest['counts']['users'] == 2, manifest['counts']
    print('OK  备份 zip：manifest + triage.db，sha256 与计数正确')

    assert b.get(BASE + '/api/admin/backup').status_code == 403
    print('OK  非管理员不能备份')

    c2 = mk_case(a, '备份后BUG ' + suffix)
    assert a.get(BASE + '/api/cases', params={'page_size': 100}).json()['total'] == 2

    # restore requires confirmation
    assert a.post(BASE + '/api/admin/restore', content=backup_bytes).status_code == 400
    assert b.post(BASE + '/api/admin/restore?confirm=RESTORE', content=backup_bytes).status_code == 403
    print('OK  恢复需要 confirm / 仅管理员可恢复')

    r = a.post(BASE + '/api/admin/restore?confirm=RESTORE', content=backup_bytes)
    assert r.status_code == 200, (r.status_code, r.text[:300])
    data = r.json()
    assert data['ok'] and data['restored_counts']['cases'] == 1, data
    assert data['safety_backup'] and os.path.exists(data['safety_backup']), data['safety_backup']
    listed = a.get(BASE + '/api/cases', params={'page_size': 100}).json()
    assert listed['total'] == 1 and listed['items'][0]['id'] == c1['id']
    assert a.get(BASE + '/api/cases/%s' % c2['id']).status_code == 404
    print('OK  恢复成功：备份后BUG消失，备份前数据回到原状，旧库 .bak 保留')

    logs = a.get(BASE + '/api/admin/audit', params={'limit': 100}).json()
    assert any(x['action'] == 'admin_restore' for x in logs)
    print('OK  恢复操作写入审计')

    # tampered checksum must be rejected and data unchanged
    manifest2 = dict(manifest)
    manifest2['db_sha256'] = '0' * 64
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('triage.db', db_bytes)
        z.writestr('manifest.json', json.dumps(manifest2, ensure_ascii=False))
    r = a.post(BASE + '/api/admin/restore?confirm=RESTORE', content=buf.getvalue())
    assert r.status_code == 400 and 'sha256' in r.text, (r.status_code, r.text[:200])
    assert a.get(BASE + '/api/cases', params={'page_size': 100}).json()['total'] == 1
    assert a.post(BASE + '/api/admin/restore?confirm=RESTORE', content=b'not-a-zip').status_code == 400
    print('OK  篡改备份/非法文件被拒绝，数据未变')

    print('\nALL PASSED')


if __name__ == '__main__':
    main()
