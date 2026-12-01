#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for v1.2.1 depth profiles + two-phase analysis (no real API calls).

Run:  python tests/test_analysis_phases.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from triage.services import ai, pipeline  # noqa: E402

MD_OK = ('# 测试问题分析报告\n\n## 结论\n定界到 L4 业务状态机：0x55 未转发到 UI。\n\n'
         '## 现象与影响\n18:47:21 平台下发 0x8108 升级任务，设备未开始下载。\n\n'
         '## 分层定界\n- L1 已排除\n- L2 已排除\n- L3 协议正常\n'
         '- L4 异常：nMsgId:85 无 UI 转发\n\n## 交接单\n请开发确认 UI 解析分支。\n')
JSON_OK = {
    'summary': '定界到 L4：0x55 未转发到 UI',
    'boundary': {'layer': 'L4', 'side': '设备侧', 'conclusion': '定界到 L4 业务状态机', 'confidence': '中'},
    'timeline': [{'time': '18:47:24', 'event': 'nMsgId:85 无转发', 'evidence': 'MA=>VA_COCKPIT nMsgId:85'}],
    'layers': [{'layer': 'L1', 'verdict': '已排除', 'evidence': 'no link error'},
               {'layer': 'L4', 'verdict': '异常', 'evidence': 'nMsgId:85 未转发'}],
    'confirmed_by_test': ['0x8108 已收到并解析'],
    'suspected_mechanism': '疑似 UI 解析失败（待开发确认）',
    'pending': [{'item': 'UI 解析日志', 'owner': '开发', 'how': '补日志'}],
    'next_steps': ['确认 UI 解析器'],
    'handoff': '现象/事实/排除/机制/待确认',
}


def make_case_dir():
    d = tempfile.mkdtemp(prefix='triage_phase_test_')
    os.makedirs(os.path.join(d, 'txt'))
    with open(os.path.join(d, 'txt', 'evidence.txt'), 'w', encoding='utf-8') as f:
        f.write('## 证据\n18:47:24 nMsgId:85 payload parse fail')
    skill = tempfile.mkdtemp(prefix='triage_skill_phase_')
    with open(os.path.join(skill, 'SKILL.md'), 'w', encoding='utf-8') as f:
        f.write('# demo skill\n\n## 0. 硬门槛\n测试只做定界，不做定因。\n\n'
                '## 8. 输出规范\n每条结论必须引原文。\n')
    return d, skill


def make_case():
    return {'title': 'phase test', 'event_time': '2026-11-24 18:47:21', 'time_type': 'pc',
            'project': 'demo', 'module': 'OTA', 'version': '1', 'grade': 'P1',
            'symptom': '0x55 未转发', 'output_mode': 'full',
            'files': [], 'preprocess': {'window': '18:45:21 - 18:53:21'}}


class FakeChat:
    def __init__(self, json_retries=0, md_truncate=False, json_truncate=False, plans=None,
                 json_payloads=None):
        self.calls = []
        self.json_retries = json_retries
        self.md_truncate = md_truncate
        self.json_truncate = json_truncate
        self.plans = list(plans or [])
        self.json_payloads = list(json_payloads or [])

    def __call__(self, settings, messages, max_tokens=0, json_mode=True, temperature=0.2, timeout=180):
        system = messages[0].get('content', '')
        user = messages[-1].get('content', '')
        self.calls.append({'max_tokens': max_tokens, 'json_mode': json_mode,
                           'system': system, 'system_len': len(system), 'user': user})
        if '定向检索' in system:
            plan = self.plans.pop(0) if self.plans else {'done': True, 'queries': []}
            return json.dumps(plan, ensure_ascii=False), {
                'prompt_tokens': 20, 'completion_tokens': 10,
                'finish_reason': 'stop', 'json_mode_used': True}
        if 'JSON 修复器' in system:
            return json.dumps(JSON_OK, ensure_ascii=False), {
                'prompt_tokens': 50, 'completion_tokens': 30,
                'finish_reason': 'stop', 'json_mode_used': True}
        if 'JSON 结构化器' in system or '转换为 JSON' in user:
            if self.json_truncate and self.json_retries > 0:
                self.json_retries -= 1
                return json.dumps(JSON_OK, ensure_ascii=False)[:40], {
                    'prompt_tokens': 10, 'completion_tokens': 5,
                    'finish_reason': 'length', 'json_mode_used': True}
            if self.json_retries > 0:
                self.json_retries -= 1
                return 'not json at all', {
                    'prompt_tokens': 10, 'completion_tokens': 5,
                    'finish_reason': 'stop', 'json_mode_used': True}
            payload = self.json_payloads.pop(0) if self.json_payloads else JSON_OK
            return json.dumps(payload, ensure_ascii=False), {
                'prompt_tokens': 200, 'completion_tokens': 100,
                'finish_reason': 'stop', 'json_mode_used': True}
        # phase A: markdown
        if self.md_truncate:
            self.md_truncate = False
            return MD_OK[:30], {'prompt_tokens': 100, 'completion_tokens': 50,
                                'finish_reason': 'length', 'json_mode_used': False}
        return MD_OK, {'prompt_tokens': 100, 'completion_tokens': 50,
                       'finish_reason': 'stop', 'json_mode_used': False}


def run_case(profile, fake, case=None, skill=None, case_dir=None, retrieval=False):
    d, skill_dir = make_case_dir()
    if case_dir:
        d = case_dir
    c = case or make_case()
    settings = {'api_key': 'fake', 'skill_dir': skill or skill_dir,
                'method_pack': True, 'retrieval': retrieval}
    orig = pipeline.ai.chat
    pipeline.ai.chat = fake
    try:
        result, usage, n = pipeline.analyze(c, settings, d, profile=profile)
        return result, usage, fake.calls
    finally:
        pipeline.ai.chat = orig


def test_profile_mapping():
    assert pipeline.profile_for_case({'grade': 'P0'}) == 'auto'
    assert pipeline.profile_for_case({'grade': 'P1'}) == 'auto'
    assert pipeline.profile_for_case({'grade': 'P2'}) == 'auto'
    assert pipeline.profile_for_case({}) == 'auto'
    assert pipeline.DEFAULT_PROFILE == 'auto'
    assert pipeline.PROFILES['auto']['md_tokens'] == 16000
    assert pipeline.PROFILES['auto']['max_tokens'] == 12000
    assert pipeline.PROFILES['auto']['retrieval_rounds'] == 5
    assert pipeline.PROFILES['p2']['max_tokens'] == 5000
    assert pipeline.PROFILES['p2']['md_tokens'] == 6000
    assert pipeline.PROFILES['p0']['max_tokens'] == 9000
    print('OK  档位：默认 auto（唯一 UI 档），旧 p0/p1/p2 仅 API 兼容')


def test_two_phase_success():
    fake = FakeChat()
    result, usage, calls = run_case('p2', fake)
    assert result['boundary']['layer'] == 'L4'
    assert result.get('analysis_md') == MD_OK
    assert result.get('report_md') == MD_OK
    assert usage['profile'] == 'p2' and usage['profile_label']
    phases = [a['phase'] for a in usage['attempts']]
    assert phases[:2] == ['analysis', 'json'], phases
    assert calls[0]['json_mode'] is False and calls[1]['json_mode'] is True
    assert usage['phases'] and len(usage['phases']) == 2
    assert calls[0]['system_len'] > 100
    print('OK  两阶段成功：Markdown -> JSON，phases=%s，tokens=%s+%s' % (
        phases, usage['prompt_tokens'], usage['completion_tokens']))


def test_method_pack_enabled():
    fake = FakeChat()
    _r, _u, calls = run_case('p2', fake)
    assert '测试只做定界' in calls[0]['system'] or '硬门槛' in calls[0]['system'], calls[0]['system'][:200]
    print('OK  方法提示包默认启用（system %d 字符）' % calls[0]['system_len'])


def test_md_truncation_retry():
    fake = FakeChat(md_truncate=True)
    result, usage, calls = run_case('p2', fake)
    phases = [a['phase'] for a in usage['attempts']]
    assert 'analysis_retry' in phases, phases
    assert result['analysis_md'] == MD_OK
    print('OK  Markdown 截断 -> 加长重试（phases=%s）' % phases)


def test_json_repair():
    fake = FakeChat(json_retries=1)
    result, usage, calls = run_case('p2', fake)
    phases = [a['phase'] for a in usage['attempts']]
    assert 'json_repair' in phases, phases
    assert result.get('_json_repaired') is True and usage['repaired'] is True
    print('OK  JSON 非法 -> 自动修复（phases=%s）' % phases)


def test_json_truncation_retry():
    fake = FakeChat(json_truncate=True, json_retries=1)
    result, usage, calls = run_case('p1', fake)
    phases = [a['phase'] for a in usage['attempts']]
    assert 'json_retry' in phases, phases
    assert result['boundary']['layer'] == 'L4'
    print('OK  JSON 截断 -> 加长重试（phases=%s）' % phases)


def test_p0_budget():
    fake = FakeChat()
    _r, usage, calls = run_case('p0', fake)
    assert calls[0]['max_tokens'] == pipeline.PROFILES['p0']['md_tokens']
    assert calls[1]['max_tokens'] == pipeline.PROFILES['p0']['max_tokens']
    assert usage['profile'] == 'p0'
    print('OK  P0 预算：md=%d, json=%d' % (calls[0]['max_tokens'], calls[1]['max_tokens']))


def test_retrieval_round_enabled():
    d, _skill = make_case_dir()
    with open(os.path.join(d, 'txt', 'slice_x.log.txt'), 'w', encoding='utf-8') as f:
        f.write('[18:47:21:000]2026-11-24 18:47:21 WARN payload parse fail msgId=0x55\n'
                '[18:47:22:000]2026-11-24 18:47:22 INFO COCKPIT=>UI uCmdID:0x55\n')
    c = make_case()
    c['files'] = [{'name': 'x.log', 'kind': 'log', 'size': 10}]
    plans = [
        {'reasoning': '先查 0x55', 'done': False,
         'queries': [{'tool': 'grep', 'file': 'x.log', 'pattern': '0x55', 'max': 10},
                     {'tool': 'protocol_stats', 'file': 'x.log'}]},
        {'reasoning': '已找到', 'done': True, 'queries': []},
    ]
    fake = FakeChat(plans=plans)
    result, usage, calls = run_case('p2', fake, case=c, case_dir=d, retrieval=True)
    assert usage['retrieval']['rounds'] == 1, usage['retrieval']
    phases = [a['phase'] for a in usage['attempts']]
    assert 'retrieval_plan_1' in phases, phases
    md_call = [x for x in calls if '定向检索结果' in x['user']]
    assert md_call, 'final analysis prompt did not include retrieval results'
    assert '0x55' in md_call[0]['user']
    assert result['boundary']['layer'] == 'L4'
    print('OK  定向检索一轮：phases=%s, retrieval=%s' % (phases, usage['retrieval']))


def test_retrieval_invalid_plan_falls_back():
    d, _skill = make_case_dir()
    c = make_case()
    c['files'] = [{'name': 'x.log', 'kind': 'log', 'size': 10}]
    fake = FakeChat(plans=[{'queries': 'not-a-list', 'done': False}])
    result, usage, calls = run_case('p2', fake, case=c, case_dir=d, retrieval=True)
    assert result['boundary']['layer'] == 'L4'
    assert usage['retrieval']['errors'] >= 1, usage['retrieval']
    print('OK  非法检索计划 -> 回退确定性证据，分析仍完成（errors=%d）'
          % usage['retrieval']['errors'])


def test_auto_adaptive_fill():
    d, _skill = make_case_dir()
    with open(os.path.join(d, 'txt', 'slice_x.log.txt'), 'w', encoding='utf-8') as f:
        f.write('[18:47:24:000]2026-11-24 18:47:21 WARN payload parse fail msgId=0x55\n')
    c = make_case()
    c['files'] = [{'name': 'x.log', 'kind': 'log', 'size': 10}]
    no_token = dict(JSON_OK)
    with_token = dict(JSON_OK)
    with_token['summary'] = '定界到 L4：0x55 提示链路异常'
    with_token['boundary'] = dict(JSON_OK['boundary'], conclusion='定界到 L4：0x55 提示链路异常')
    fake = FakeChat(json_payloads=[no_token, with_token])
    result, usage, calls = run_case('auto', fake, case=c, case_dir=d)
    assert usage['profile'] == 'auto' and usage['auto'] is True, usage
    assert '0x55' in result.get('summary', ''), result.get('summary')
    assert any(x.get('stage') == 'core_evidence_fill' for x in usage.get('adaptive') or []), usage.get('adaptive')
    phases = [a['phase'] for a in usage['attempts']]
    assert any(p.startswith('json_adaptive') for p in phases), phases
    print('OK  auto 自适应补证：%s -> 结论含 0x55（adaptive=%s）'
          % (phases, usage.get('adaptive')))


def main():
    test_profile_mapping()
    test_two_phase_success()
    test_method_pack_enabled()
    test_md_truncation_retry()
    test_json_repair()
    test_json_truncation_retry()
    test_p0_budget()
    test_retrieval_round_enabled()
    test_retrieval_invalid_plan_falls_back()
    test_auto_adaptive_fill()
    print('\nALL PASSED')


if __name__ == '__main__':
    main()
