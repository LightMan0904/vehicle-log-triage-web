#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for tolerant JSON parsing and pipeline retry/repair (no network calls).

Run:  python tests/test_ai_json.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from triage.services import ai, pipeline  # noqa: E402


def check_parse():
    assert ai.parse_json('{"a": 1}') == {'a': 1}
    assert ai.parse_json('```json\n{"a": 1}\n```') == {'a': 1}
    assert ai.parse_json('说明文字 {"a": 1} 尾巴') == {'a': 1}
    assert ai.parse_json('{"a": 1,}') == {'a': 1}
    assert ai.parse_json('{"a": "l1\nl2"}') == {'a': 'l1\nl2'}
    assert ai.parse_json('{"a": 1}', finish_reason='stop') == {'a': 1}
    bad_cases = [('', None), ('{"a": {"b": 1}', None), ('not json', None), ('{"a": 1', 'length')]
    for bad, fr in bad_cases:
        try:
            ai.parse_json(bad, fr)
        except ai.AIJSONError as e:
            assert fr != 'length' or '截断' in str(e), str(e)
        else:
            raise AssertionError('should fail: %r' % bad)
    print('OK  parse_json: 合法/围栏/夹杂文字/尾逗号/字符串内换行/截断报错')


def _case_dir_with_evidence():
    d = tempfile.mkdtemp(prefix='triage_ai_test_')
    os.makedirs(os.path.join(d, 'txt'))
    with open(os.path.join(d, 'txt', 'evidence.txt'), 'w', encoding='utf-8') as f:
        f.write('证据：18:47:21 payload parse fail msgId=0x55')
    return d


def check_pipeline_repair():
    calls = []

    def fake_chat(settings, messages, max_tokens=0, json_mode=True, temperature=0.2, timeout=180):
        calls.append(messages[-1]['content'][:40])
        if len(calls) == 1:
            return '这是说明 {"broken": ', {'prompt_tokens': 10, 'completion_tokens': 5,
                                           'finish_reason': 'stop', 'json_mode_used': True}
        return ('{"summary": "修复成功", "boundary": {"layer": "L3", "conclusion": "ok"}}',
                {'prompt_tokens': 6, 'completion_tokens': 4,
                 'finish_reason': 'stop', 'json_mode_used': True})

    orig = pipeline.ai.chat
    pipeline.ai.chat = fake_chat
    try:
        d = _case_dir_with_evidence()
        result, usage, _ = pipeline.analyze({'output_mode': 'lite', 'title': 't'},
                                           {'api_key': 'x'}, d)
        assert result.get('_json_repaired') is True
        assert usage['prompt_tokens'] == 16 and usage['completion_tokens'] == 9, usage
        assert usage['repaired'] is True and len(usage['attempts']) == 2, usage
        print('OK  pipeline: 非法 JSON -> 自动修复成功（usage/attempts/repaired 正确）')
    finally:
        pipeline.ai.chat = orig


def check_pipeline_truncation_retry():
    calls = []

    def fake_chat(settings, messages, max_tokens=0, json_mode=True, temperature=0.2, timeout=180):
        calls.append(max_tokens)
        if len(calls) == 1:
            return '{"a": 1', {'prompt_tokens': 10, 'completion_tokens': 5,
                               'finish_reason': 'length', 'json_mode_used': True}
        return ('{"summary": "ok", "boundary": {"conclusion": "ok"}}',
                {'prompt_tokens': 8, 'completion_tokens': 3,
                 'finish_reason': 'stop', 'json_mode_used': True})

    orig = pipeline.ai.chat
    pipeline.ai.chat = fake_chat
    try:
        d = _case_dir_with_evidence()
        result, usage, _ = pipeline.analyze({'output_mode': 'lite'}, {'api_key': 'x'}, d)
        assert result.get('boundary', {}).get('conclusion') == 'ok'
        assert len(calls) == 2 and calls[1] > calls[0], calls
        assert usage['finish_reason'] == 'stop'
        print('OK  pipeline: 截断 -> 加长重试成功（max_tokens %s -> %s）' % (calls[0], calls[1]))
    finally:
        pipeline.ai.chat = orig


def check_pipeline_failure_meta():
    def fake_chat(settings, messages, max_tokens=0, json_mode=True, temperature=0.2, timeout=180):
        return '{"broken": ', {'prompt_tokens': 3, 'completion_tokens': 2,
                               'finish_reason': 'stop', 'json_mode_used': False}

    orig = pipeline.ai.chat
    pipeline.ai.chat = fake_chat
    try:
        d = _case_dir_with_evidence()
        try:
            pipeline.analyze({'output_mode': 'lite'}, {'api_key': 'x'}, d)
        except ai.AIJSONError as e:
            assert e.raw and e.meta
            assert e.meta['attempts'] and e.meta['usage']['prompt_tokens'] > 0, e.meta
            assert e.meta['json_mode_used'] is False
            print('OK  pipeline: 连续失败 -> AIJSONError 携带原始输出/meta/usage')
        else:
            raise AssertionError('should raise AIJSONError')
    finally:
        pipeline.ai.chat = orig


def main():
    check_parse()
    check_pipeline_repair()
    check_pipeline_truncation_retry()
    check_pipeline_failure_meta()
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
