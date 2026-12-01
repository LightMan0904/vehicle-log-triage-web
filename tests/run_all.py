#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Full regression runner: starts an isolated server per feature test, then reports.

Usage:  python tests/run_all.py [--port 8790]
Notes:
  - Each server-based test runs on a fresh TRIAGE_DATA_DIR (tests/_run_data).
  - Raw logs / real-case data are read-only inputs; nothing under data/ is touched.
  - Requires TRIAGE_SKILL_DIR (or the default local skill path) for preprocessing/xlsx tests.
  - Writes tests/REGRESSION.md with the result table.
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
DATA = os.path.join(ROOT, 'tests', '_run_data')
SERVER_LOG = os.path.join(ROOT, 'tests', '_run_server.log')

UNIT_TESTS = [
    ('repo_unit', 'test_repo.py'),
    ('ai_json_unit', 'test_ai_json.py'),
    ('evidence_unit', 'test_evidence.py'),
    ('skillpack_unit', 'test_skillpack.py'),
    ('analysis_phases_unit', 'test_analysis_phases.py'),
    ('retrieval_unit', 'test_retrieval.py'),
    ('ui_contract_unit', 'test_ui_contract.py'),
]

SERVER_TESTS = [
    ('smoke_core', 'smoke_test.py'),
    ('time_parse', 'test_time_parse.py'),
    ('analysis_flow', 'test_analysis_flow.py'),
    ('chat_locate', 'test_chat_locate.py'),
    ('preprocess_options', 'test_preprocess_options.py'),
    ('preprocess_device', 'test_preprocess_device.py'),
    ('case_workspace', 'test_case_workspace.py'),
    ('report_edit', 'test_report_edit.py'),
    ('usage_api', 'test_usage.py'),
    ('real_case_53MB', 'test_real_case.py'),
    ('backup_restore', 'test_backup.py'),
    ('batch_ops', 'test_batch.py'),
    ('batch_reports_zip', 'test_batch_reports.py'),
    ('dingtalk_login', 'test_dingtalk.py'),
    ('download_defect_csv', 'test_export.py'),
    ('global_search', 'test_global_search.py'),
    ('knowledge_base', 'test_knowledge.py'),
    ('links_merge', 'test_links.py'),
    ('notifications_webhook', 'test_notify.py'),
    ('notify_rules', 'test_notify_rules.py'),
    ('attachment_preview', 'test_preview.py'),
    ('projects_dashboard', 'test_projects.py'),
    ('result_compare_adopt', 'test_result_compare.py'),
    ('result_manual_edit', 'test_result_edit.py'),
    ('similar_cases', 'test_similar.py'),
    ('stats_dashboard', 'test_stats.py'),
]


def skill_dir():
    d = os.environ.get('TRIAGE_SKILL_DIR')
    if d:
        return d
    default = os.path.join(os.path.expanduser('~'), '.dsh', 'skills', 'vehicle-log-triage')
    return default if os.path.isdir(default) else ''


def wait_health(base, timeout=40):
    end = time.time() + timeout
    while time.time() < end:
        try:
            r = httpx.get(base + '/api/health', timeout=2)
            if r.status_code == 200 and r.json().get('ok'):
                return r.json()
        except Exception:
            pass
        time.sleep(0.4)
    return None


def run_cmd(args, timeout=900):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=timeout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=int(os.environ.get('TRIAGE_TEST_PORT', '8790')))
    ap.add_argument('--unit-only', action='store_true',
                    help='only run offline unit tests (used by CI; no servers, no model calls)')
    args = ap.parse_args()
    base = 'http://127.0.0.1:%d' % args.port
    skill = skill_dir()
    try:
        version = open(os.path.join(ROOT, 'VERSION'), encoding='utf-8').read().strip()
    except Exception:
        version = '?'
    started = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    results = []
    if args.unit_only:
        print('=== offline unit tests v%s ===' % version)
    else:
        print('=== full regression v%s (port %d) ===' % (version, args.port))
    if not skill:
        print('WARN: TRIAGE_SKILL_DIR not set and default skill path missing; preprocessing/xlsx tests may fail')

    for name, script in UNIT_TESTS:
        r = run_cmd([PY, os.path.join(ROOT, 'tests', script)], timeout=120)
        ok = r.returncode == 0
        note = ((r.stdout or '').strip().splitlines() or [''])[-1] if ok else (r.stderr or '')[-300:]
        results.append((name, ok, note))
        print(('PASS' if ok else 'FAIL'), name)
        if not ok:
            print(((r.stdout or '') + '\n' + (r.stderr or '')).strip()[-600:])

    if args.unit_only:
        passed = sum(1 for _, ok, _ in results)
        lines = ['# 单元测试记录（v%s）' % version, '',
                 '- 时间：%s' % started,
                 '- 结果：%d/%d 通过' % (passed, len(results)),
                 '- 说明：仅运行离线单测，不启动服务、不调用模型、不读取真实数据。',
                 '', '| 用例 | 结果 | 备注 |', '|---|---|---|']
        for name, ok, note in results:
            note = (note or '').replace('|', '/').replace('\n', ' ')[:120]
            lines.append('| %s | %s | %s |' % (name, 'PASS' if ok else 'FAIL', note))
        with open(os.path.join(ROOT, 'tests', 'REGRESSION.md'), 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
        print('\n%d/%d unit tests passed (unit-only)' % (passed, len(results)))
        return 0 if passed == len(results) else 1

    for name, script in SERVER_TESTS:
        shutil.rmtree(DATA, ignore_errors=True)
        env = os.environ.copy()
        env.update({'TRIAGE_DATA_DIR': DATA, 'PYTHONIOENCODING': 'utf-8',
                    'PYTHONUNBUFFERED': '1', 'TRIAGE_DINGTALK_MOCK': '1'})
        if skill:
            env['TRIAGE_SKILL_DIR'] = skill
        open(SERVER_LOG, 'wb').close()
        log = open(SERVER_LOG, 'ab')
        proc = subprocess.Popen([PY, '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1',
                                 '--port', str(args.port)], cwd=ROOT, env=env,
                                stdout=log, stderr=log)
        try:
            if not wait_health(base):
                results.append((name, False, 'server failed to start'))
                print('FAIL', name, '(server failed)')
                continue
            r = run_cmd([PY, os.path.join(ROOT, 'tests', script), base], timeout=900)
            ok = r.returncode == 0
            if ok:
                note = ((r.stdout or '').strip().splitlines() or [''])[-1]
            else:
                note = ((r.stdout or '') + '\n' + (r.stderr or '')).strip()[-600:]
            results.append((name, ok, note))
            print(('PASS' if ok else 'FAIL'), name)
            if not ok:
                print(note)
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            log.close()

    if os.name == 'nt':
        r = run_cmd(['powershell', '-NoProfile', '-File', os.path.join(ROOT, 'tests', 'test_ops.ps1'),
                     '-Python', PY, '-Port', str(args.port + 1)], timeout=300)
        ok = r.returncode == 0
        note = ((r.stdout or '').strip().splitlines() or [''])[-1] if ok else (r.stderr or '')[-400:]
        results.append(('ops_scripts', ok, note))
        print(('PASS' if ok else 'FAIL'), 'ops_scripts')
        if not ok:
            print(note)

    shutil.rmtree(DATA, ignore_errors=True)
    passed = sum(1 for _, ok, _ in results if ok)
    lines = ['# 回归记录（v%s）' % version, '',
             '- 时间：%s' % started,
             '- 结果：%d/%d 通过' % (passed, len(results)),
             '- 说明：每个服务端用例使用独立数据目录（tests/_run_data），不触碰 data/ 与真实数据。',
             '', '| 用例 | 结果 | 备注 |', '|---|---|---|']
    for name, ok, note in results:
        note = (note or '').replace('|', '/').replace('\n', ' ')[:120]
        lines.append('| %s | %s | %s |' % (name, 'PASS' if ok else 'FAIL', note))
    with open(os.path.join(ROOT, 'tests', 'REGRESSION.md'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    print('\n%d/%d passed; report: tests/REGRESSION.md' % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
