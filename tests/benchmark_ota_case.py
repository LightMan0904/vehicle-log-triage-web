#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Real-model benchmark for the saved otaCase (v1.2.4 final acceptance).

Reads the local user settings (API key stays in memory, never printed) and the
saved case metadata, copies raw files into tests/_bench_case, runs the full
preprocess + analysis pipeline with the requested profile, and writes a summary
under tests/benchmarks/ (full result JSON/Markdown stays local).

Run:
    python tests/benchmark_ota_case.py --profile p2
    python tests/benchmark_ota_case.py --profile p0
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from triage.services import pipeline  # noqa: E402

DB = os.path.join(ROOT, 'data', 'triage.db')
SRC_CASE = os.path.join(ROOT, 'data', 'cases', '20261130-223456-case-d0519c')
CASE_ID = '20261130-223456-case-d0519c'
WORK = os.path.join(ROOT, 'tests', '_bench_case')
OUT_DIR = os.path.join(ROOT, 'tests', 'benchmarks')


def load_inputs():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    user = json.loads(con.execute('select data from users limit 1').fetchone()['data'])
    case = json.loads(con.execute('select data from cases where id=?', (CASE_ID,)).fetchone()['data'])
    con.close()
    settings = dict(user.get('settings') or {})
    settings.setdefault('skill_dir', os.path.join(os.path.expanduser('~'), '.dsh', 'skills',
                                                  'vehicle-log-triage'))
    settings.setdefault('python_exe', sys.executable)
    return settings, case


def prepare_case(case):
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(os.path.join(WORK, 'raw'))
    shutil.copytree(os.path.join(SRC_CASE, 'raw'), os.path.join(WORK, 'raw'), dirs_exist_ok=True)
    case = dict(case)
    case['files'] = list(case.get('files') or [])
    case['preprocess'] = None
    # Keep the benchmark deterministic: use the known event time and PC clock.
    case['event_time'] = '2026-11-24 18:47:21'
    case['time_type'] = 'pc'
    return case


def keyword_checks(result, evidence, manifest):
    fields = {
        'summary': result.get('summary'), 'boundary': result.get('boundary'),
        'timeline': result.get('timeline'), 'layers': result.get('layers'),
        'confirmed_by_test': result.get('confirmed_by_test'),
        'suspected_mechanism': result.get('suspected_mechanism'),
        'pending': result.get('pending'), 'next_steps': result.get('next_steps'),
        'handoff': result.get('handoff'), 'analysis_md': result.get('analysis_md'),
    }
    text = json.dumps(fields, ensure_ascii=False)
    low = text.lower()
    ev_low = (evidence or '').lower()
    checks = {
        'C1 0x8108 下发/应答': '0x8108' in text or 'x8108' in ev_low,
        'C2 uOtaStep=2 / uOtaState=23':
            (('uotastep' in low or 'uotastate' in low or 'step' in low)
             and ('23' in low or '=23' in low)),
        'C3 0x55 / UI 转发链路': ('0x55' in text) and ('ui' in low or '转发' in text or 'cockpit' in low),
        'C4 失败链路 nMsgId:85 / ProcMappCmd': ('nmsgid' in low or 'procmappcmd' in low
                                                or 'msgid:85' in low),
        'C5 gbk/parse fail/nul': any(k in low for k in ('gbk', 'payload parse fail', 'nul=')),
    }
    evidence_hits = {
        '0x55': ev_low.count('0x55'),
        'uCmdID': ev_low.count('ucmdid'),
        'gbk': ev_low.count('gbk'),
        'payload parse fail': ev_low.count('payload parse fail'),
        'ProcMappCmd': ev_low.count('procmappcmd'),
        'uOtaStep': ev_low.count('uotastep'),
        '0x8108': ev_low.count('0x8108'),
    }
    missing_fields = [k for k, v in fields.items() if v in (None, '')]
    return {'checks': checks, 'passed': sum(checks.values()),
            'evidence_hits': evidence_hits, 'missing_fields': missing_fields}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--profile', default='p2', choices=list(pipeline.PROFILES))
    ap.add_argument('--timeout', type=int, default=900)
    ap.add_argument('--full', action='store_true',
                    help='save full result + markdown (contains log snippets); default saves summary only')
    args = ap.parse_args()
    settings, case = load_inputs()
    if not settings.get('api_key'):
        raise SystemExit('no API key in local settings; abort')
    case = prepare_case(case)
    os.makedirs(OUT_DIR, exist_ok=True)
    print('profile=%s provider=%s model=%s' % (args.profile, settings.get('provider'),
                                               settings.get('model')), flush=True)
    t0 = time.time()
    info = pipeline.preprocess(case, settings, WORK)
    case['preprocess'] = info
    t1 = time.time()
    print('preprocess %.1fs window=%s evidence=%s chars version=%s'
          % (t1 - t0, info.get('window'), info.get('evidence_chars'), info.get('evidence_version')),
          flush=True)
    progress = []

    def cb(phase, message='', text='', kind='content'):
        if phase != 'delta':
            progress.append((phase, message))
            print('  phase=%s %s' % (phase, message), flush=True)

    try:
        result, usage, ev_chars = pipeline.analyze(case, settings, WORK,
                                                   profile=args.profile,
                                                   deadline=time.time() + args.timeout,
                                                   progress_cb=cb)
    except Exception as e:
        print('ANALYSIS FAILED:', type(e).__name__, str(e)[:600], flush=True)
        raise
    t2 = time.time()
    evidence = open(os.path.join(WORK, 'txt', 'evidence.txt'), encoding='utf-8',
                    errors='replace').read()
    checks = keyword_checks(result, evidence, info.get('evidence_manifest') or {})
    summary = {
        'version': open(os.path.join(ROOT, 'VERSION'), encoding='utf-8').read().strip(),
        'profile': args.profile,
        'provider': settings.get('provider'),
        'model': settings.get('model'),
        'event_time': case['event_time'],
        'preprocess_seconds': round(t1 - t0, 1),
        'analysis_seconds': round(t2 - t1, 1),
        'evidence_chars': info.get('evidence_chars'),
        'usage': {k: v for k, v in (usage or {}).items() if k in
                  ('prompt_tokens', 'completion_tokens', 'repaired', 'md_truncated')},
        'attempts': usage.get('attempts'),
        'retrieval': usage.get('retrieval'),
        'checks': checks,
    }
    stamp = time.strftime('%Y%m%d-%H%M%S')
    out_json = os.path.join(OUT_DIR, 'otaCase_%s_%s.json' % (args.profile, stamp))
    payload = {'summary': summary, 'result': result} if args.full else {'summary': summary}
    with open(out_json, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    if args.full:
        with open(os.path.join(OUT_DIR, 'otaCase_%s_%s.md' % (args.profile, stamp)),
                  'w', encoding='utf-8') as f:
            f.write(result.get('analysis_md') or '# (no markdown)\n')
    print('\nRESULT: %ss analysis, evidence %s chars, tokens prompt=%s completion=%s'
          % (round(t2 - t1, 1), info.get('evidence_chars'),
             (usage or {}).get('prompt_tokens'), (usage or {}).get('completion_tokens')),
          flush=True)
    print('retrieval=%s attempts=%s' % (json.dumps(usage.get('retrieval'), ensure_ascii=False),
                                        json.dumps(usage.get('attempts'), ensure_ascii=False)),
          flush=True)
    print('checks: %d/5 %s' % (checks['passed'], checks['checks']), flush=True)
    print('evidence_hits:', json.dumps(checks['evidence_hits'], ensure_ascii=False), flush=True)
    print('missing_fields:', checks['missing_fields'], flush=True)
    print('saved:', out_json, flush=True)
    shutil.rmtree(WORK, ignore_errors=True)
    return 0 if checks['passed'] >= 4 else 1


if __name__ == '__main__':
    sys.exit(main())
