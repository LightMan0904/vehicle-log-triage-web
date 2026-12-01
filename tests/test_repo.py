#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit test for repo.py (stdlib sqlite3): migration, CRUD, sessions, analyses.

Run:  python tests/test_repo.py
Uses a temporary data dir via TRIAGE_DATA_DIR; never touches the real data dir.
"""
import json
import os
import shutil
import sys
import tempfile

tmp = tempfile.mkdtemp(prefix='triage_repo_test_')
os.environ['TRIAGE_DATA_DIR'] = tmp

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from triage.storage import repo  # noqa: E402

try:
    # prepare legacy v0.2 JSON storage
    cdir = os.path.join(tmp, 'cases', 'legacy-1')
    os.makedirs(cdir)
    legacy = {
        'id': 'legacy-1', 'title': 'legacy case', 'event_time': '2026-01-01 10:00:00',
        'time_type': 'pc', 'project': 'demo', 'module': 'ota', 'version': 'SOC-1.0.0',
        'symptom': 'legacy symptom', 'grade': 'P1', 'owner': 'alice', 'status': 'done',
        'created_at': '2026-01-01 10:00:00', 'files': [], 'result': None,
    }
    json.dump(legacy, open(os.path.join(cdir, 'case.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    adir = os.path.join(cdir, 'analyses')
    os.makedirs(adir)
    json.dump({'id': 'a-1', 'case_id': 'legacy-1', 'mode': 'lite', 'status': 'done',
               'started_at': '2026-01-01 10:01:00', 'result': {}},
              open(os.path.join(adir, 'a-1.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    users = {'alice': {'salt': '00', 'password': 'x', 'is_admin': True, 'settings': {}}}
    json.dump(users, open(os.path.join(tmp, 'users.json'), 'w', encoding='utf-8'), ensure_ascii=False)

    repo.init()
    mig = repo.migrate_from_json()
    assert mig['migrated'] and mig['cases'] == 1 and mig['users'] == 1 and mig['analyses'] == 1, mig
    again = repo.migrate_from_json()
    assert again.get('migrated') is False
    print('OK  JSON -> SQLite 迁移（幂等）')

    c = repo.get_case('legacy-1')
    assert c and c['title'] == 'legacy case'
    assert isinstance(c['version'], int) and c.get('version_text') == 'SOC-1.0.0'
    print('OK  旧版 version 字符串迁移为 version/version_text')

    c['title'] = 'edited'
    c['version'] = 2
    repo.put_case(c)
    assert repo.get_case('legacy-1')['title'] == 'edited'
    assert len(repo.all_cases()) == 1
    print('OK  BUG upsert / 读取')

    repo.put_analysis({'id': 'a-2', 'case_id': 'legacy-1', 'mode': 'full', 'status': 'done',
                       'started_at': '2026-01-02 10:00:00', 'result': {}})
    items = repo.list_analyses('legacy-1')
    assert len(items) == 2 and items[0]['id'] == 'a-2'
    print('OK  分析记录按时间倒序')

    repo.put_session('tok-1', 'alice', 9999999999)
    assert repo.get_session('tok-1') == 'alice'
    repo.put_session('tok-expired', 'alice', 1)
    assert repo.get_session('tok-expired') is None
    repo.delete_session('tok-1')
    assert repo.get_session('tok-1') is None
    print('OK  会话持久化 / 过期清理')

    repo.delete_case('legacy-1')
    assert repo.get_case('legacy-1') is None and not repo.list_analyses('legacy-1')
    print('OK  BUG删除（级联分析记录）')

    repo.add_audit('alice', 'login', ip='127.0.0.1')
    repo.add_audit('alice', 'case_update', 'case', 'legacy-1', detail='{"title":"x"}')
    logs = repo.list_audit(limit=10)
    assert len(logs) == 2 and logs[0]['action'] == 'case_update'
    assert len(repo.list_audit(actor='alice')) == 2
    assert len(repo.list_audit(action='login')) == 1
    print('OK  审计日志写入/过滤')

    repo.add_project_member('demo', 'alice')
    assert repo.projects_of('alice') == {'demo'}
    assert repo.all_project_members().get('demo') == ['alice']
    repo.remove_project_member('demo', 'alice')
    assert repo.projects_of('alice') == set()
    print('OK  项目成员')

    counts = repo.counts()
    assert counts['users'] == 1 and counts['cases'] == 0 and counts['audit'] == 2
    print('OK  counts:', counts)

    print('\nALL PASSED')
finally:
    shutil.rmtree(tmp, ignore_errors=True)
