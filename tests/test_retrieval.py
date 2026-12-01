#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for the bounded retrieval loop (v1.2.2), no server/API needed.

Run:  python tests/test_retrieval.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from triage.services import retrieval  # noqa: E402


def make_case_dir():
    d = tempfile.mkdtemp(prefix='triage_retrieval_test_')
    txt = os.path.join(d, 'txt')
    os.makedirs(txt)
    lines = ['[18:45:22:000]2026-11-24 18:45:22 INFO boot'] + [
        '[18:47:21:000]2026-11-24 18:47:21 WARN payload parse fail msgId=0x55'] + [
        '[18:47:22:000]2026-11-24 18:47:22 INFO COCKPIT=>UI uCmdID:0x55 nMsgId:85'] + [
        '[18:47:23:000]2026-11-24 18:47:23 INFO uOtaStep: 1 >> 2, uOtaState: 9 >> 23'] + [
        '[18:48:00:000]2026-11-24 18:48:00 INFO success download done'] + [
        '[18:49:00:000]2026-11-24 18:49:00 ERROR fail timeout']
    with open(os.path.join(txt, 'slice_x.log.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    return d


def make_case():
    return {'title': 'retrieval test', 'event_time': '2026-11-24 18:47:21', 'time_type': 'pc',
            'project': 'demo', 'module': 'OTA', 'grade': 'P1', 'symptom': '0x55',
            'files': [{'name': 'x.log', 'kind': 'log', 'size': 100}],
            'preprocess': {'window': '18:45:21 - 18:53:21'}}


def normalize_and_execute(raw_plan, case=None, case_dir=None):
    case = case or make_case()
    d = case_dir or make_case_dir()
    clean, errors = retrieval.normalize_plan(raw_plan)
    text, stats = retrieval.execute_queries(case, d, clean)
    return clean, errors, text, stats


def test_grep_and_time_filter():
    plan = {'queries': [{'tool': 'grep', 'file': 'x.log', 'pattern': '0x55|uCmdID',
                         'max': 10, 'start': '18:47:00', 'end': '18:48:00'}]}
    clean, errors, text, stats = normalize_and_execute(plan)
    assert not errors, errors
    assert clean['queries'][0]['max'] == 10
    assert '0x55' in text and '命中' in text
    assert stats['hits'] >= 2, stats
    print('OK  grep + 时间过滤：%d 行命中' % stats['hits'])


def test_context_state_stats_contrast():
    plan = {'queries': [
        {'tool': 'context', 'file': 'x.log', 'line': 3, 'before': 1, 'after': 1},
        {'tool': 'state_sequence', 'file': 'x.log'},
        {'tool': 'protocol_stats', 'file': 'x.log'},
        {'tool': 'contrast', 'file': 'x.log'},
        {'tool': 'list_files'},
    ]}
    clean, errors, text, stats = normalize_and_execute(plan)
    assert not errors, errors
    assert 'uOtaStep' in text and '状态' in text or 'uOtaState' in text
    assert '0x55' in text and '次' in text
    assert '成功' in text and '失败' in text
    assert 'x.log' in text
    print('OK  context/state_sequence/protocol_stats/contrast/list_files 全部可执行')


def test_invalid_queries_are_errors():
    plan = {'queries': [
        {'tool': 'grep', 'file': '../secret.txt', 'pattern': 'x'},
        {'tool': 'grep', 'file': 'x.log', 'pattern': '(['},
        {'tool': 'shell', 'cmd': 'rm -rf /'},
        {'tool': 'grep', 'file': 'x.log', 'pattern': 'x' * 200},
    ]}
    clean, errors = retrieval.normalize_plan(plan)
    assert len(clean['queries']) == 0, clean
    assert len(errors) >= 3, errors
    d = make_case_dir()
    text, stats = retrieval.execute_queries(make_case(), d, {'queries': [
        {'tool': 'grep', 'file': '../secret.txt', 'pattern': 'x'}]})
    assert '错误' in text and stats['errors'] == 1, (text, stats)
    print('OK  非法计划/路径穿越/坏正则/未知工具均被拒绝或转为错误文本')


def test_limits_and_budget():
    clean, errors = retrieval.normalize_plan({'queries': [
        {'tool': 'grep', 'file': 'x.log', 'pattern': 'x', 'max': 9999, 'before': 99, 'after': 99}
        for _ in range(20)]})
    assert len(clean['queries']) == retrieval.MAX_QUERIES, len(clean['queries'])
    q = clean['queries'][0]
    assert q['max'] == retrieval.MAX_MATCHES and q['before'] == retrieval.MAX_CONTEXT, q
    d = make_case_dir()
    text, stats = retrieval.execute_queries(make_case(), d, {'queries': [
        {'tool': 'grep', 'file': 'x.log', 'pattern': '.*', 'max': 80}]}, budget=300)
    assert len(text) <= 320, len(text)
    print('OK  上限生效：queries<=6, max<=80, context<=2, 结果预算截断')


def test_plan_prompt():
    case = make_case()
    msgs = retrieval.plan_messages(case, ['x.log'], '证据摘要', 1, 2)
    assert '检索' in msgs[0]['content'] and 'grep' in msgs[0]['content']
    assert 'x.log' in msgs[1]['content'] and '第 1/2 轮' in msgs[1]['content']
    print('OK  查询计划提示包含工具说明/文件/轮次')


def main():
    test_grep_and_time_filter()
    test_context_state_stats_contrast()
    test_invalid_queries_are_errors()
    test_limits_and_budget()
    test_plan_prompt()
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
