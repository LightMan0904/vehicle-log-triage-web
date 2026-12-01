#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-to-end test with real-size logs (default: cases/otaCase).

Run (app must be running):  python tests/test_real_case.py [base_url] [case_dir]
The case is soft+hard deleted at the end, so it leaves no copy in data/.
"""
import os
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:8765').rstrip('/')
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, 'cases', 'otaCase')


def wait_health():
    for _ in range(40):
        try:
            r = httpx.get(BASE + '/api/health', timeout=3)
            if r.status_code == 200 and r.json().get('ok'):
                return r.json()
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit('服务未启动：' + BASE)


def main():
    health = wait_health()
    print('health:', health)
    assert os.path.isdir(CASE_DIR), 'missing case dir: ' + CASE_DIR
    files = [f for f in sorted(os.listdir(CASE_DIR)) if f.lower().endswith(('.log', '.rtf', '.txt', '.pcap'))]
    assert files, 'no log files in ' + CASE_DIR
    desc = ''
    dpath = os.path.join(CASE_DIR, 'otaCaseDescribe.txt')
    if os.path.exists(dpath):
        desc = open(dpath, encoding='utf-8', errors='replace').read().strip()

    c = httpx.Client(timeout=600)
    name = 'realcase_' + uuid.uuid4().hex[:6]
    r = c.post(BASE + '/api/auth/register', json={'username': name, 'password': '123456'})
    if r.status_code != 200:
        r = c.post(BASE + '/api/auth/login', json={'username': name, 'password': '123456'})
    r.raise_for_status()

    case = c.post(BASE + '/api/cases', json={
        'title': 'OTA 强制升级不下载（真实日志测试）',
        'event_time': '2026-11-24 18:47:21',
        'time_type': 'pc',
        'project': 'demo', 'module': 'OTA', 'version_text': 'SOC-1.0.0_MCU-1.0.0',
        'symptom': desc or '真实日志：平台下发 0x8108 后未开始下载升级包',
        'grade': 'P1', 'output_mode': 'lite',
    }).json()
    cid = case['id']
    print('case:', cid)

    total = 0
    for f in files:
        path = os.path.join(CASE_DIR, f)
        size = os.path.getsize(path)
        total += size
        t = time.time()
        with open(path, 'rb') as fh:
            r = c.post(BASE + '/api/cases/%s/upload' % cid, params={'name': f}, content=fh,
                       headers={'Content-Type': 'application/octet-stream'}, timeout=600)
        r.raise_for_status()
        print('upload %-40s %8.1f MB  %5.1fs' % (f, size / 1024 / 1024, time.time() - t))

    t = time.time()
    r = c.post(BASE + '/api/cases/%s/preprocess' % cid, timeout=600)
    r.raise_for_status()
    pre = r.json()['preprocess']
    print('preprocess %.1fs | window=%s | evidence=%d chars' % (time.time() - t, pre.get('window'), pre.get('evidence_chars')))
    for info in pre.get('files', []):
        print('  %-40s kind=%-4s lines_total=%s in_window=%s' % (
            info.get('name'), info.get('kind'), info.get('lines_total'), info.get('lines_in_window')))
    assert pre.get('evidence_chars', 0) > 1000

    # mock analysis (no key, 0 tokens) to exercise the full pipeline
    c.post(BASE + '/api/me/settings', json={'mock': True})
    t = time.time()
    r = c.post(BASE + '/api/cases/%s/analyze' % cid, json={'output_mode': 'lite'})
    r.raise_for_status()
    for _ in range(120):
        time.sleep(0.5)
        cur = c.get(BASE + '/api/cases/%s' % cid).json()
        if cur['status'] in ('done', 'error', 'cancelled'):
            break
    print('analysis status: %s (%.1fs)' % (cur['status'], time.time() - t))
    assert cur['status'] == 'done', cur.get('error')
    analyses = c.get(BASE + '/api/cases/%s/analyses' % cid).json()
    assert analyses and analyses[0]['status'] == 'done'
    print('analysis record:', analyses[0]['id'], analyses[0]['mode'], analyses[0]['status'])

    # list / filter / export
    data = c.get(BASE + '/api/cases', params={'q': 'OTA', 'page': 1, 'page_size': 10}).json()
    assert any(x['id'] == cid for x in data['items'])
    x = c.get(BASE + '/api/cases/export.xlsx', params={'project': 'demo'})
    assert x.status_code == 200 and len(x.content) > 2000
    print('export xlsx: %d bytes | total upload: %.1f MB' % (len(x.content), total / 1024 / 1024))

    # cleanup (soft + hard delete; hard delete needs admin = first user of a fresh DB)
    c.delete(BASE + '/api/cases/%s' % cid).raise_for_status()
    r = c.delete(BASE + '/api/cases/%s?hard=1' % cid)
    if r.status_code == 200:
        print('cleanup hard delete: ok')
    else:
        print('cleanup hard delete skipped (%s) — 请用隔离数据目录运行本测试' % r.status_code)
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
