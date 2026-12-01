#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Preprocess logs with the vehicle-log-triage skill scripts, then analyze with AI."""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

from triage import timeutil
from triage.services import ai, evidence as evidence_engine, retrieval, skillpack

# Hard-coded budgets (removed from the settings UI on purpose)
WINDOW_BEFORE_MIN = timeutil.WINDOW_BEFORE_MIN
WINDOW_AFTER_MIN = timeutil.WINDOW_AFTER_MIN
DEVICE_EXTRA_MIN = timeutil.DEVICE_EXTRA_MIN
MAX_EVIDENCE_CHARS = evidence_engine.MAX_EVIDENCE_CHARS
MAX_TOKENS_LITE = 1300
MAX_TOKENS_FULL = 2600
ANALYZE_TIMEOUT_SEC = 600
ANALYZE_MIN_RETRY_SEC = 45

# Depth profiles (v1.1.2). Two-phase: Markdown analysis first (streamable and
# human-readable), then a JSON structuring pass. P2 is the target-quality path.
PROFILES = {
    'p2': {'label': '标准分析（P2 目标）', 'evidence_chars': 32000, 'max_tokens': 5000,
           'md_tokens': 6000, 'method_chars': 5000, 'retrieval_rounds': 2, 'plan_tokens': 2000,
           'desc': '证据 32K、两阶段输出；面向 P2/P1 的默认深度'},
    'p1': {'label': '增强分析（P1）', 'evidence_chars': 40000, 'max_tokens': 7000,
           'md_tokens': 8000, 'method_chars': 7000, 'retrieval_rounds': 3, 'plan_tokens': 2400,
           'desc': '证据 40K、更长输出，含成功/失败对照'},
    'p0': {'label': '调查模式（P0）', 'evidence_chars': 60000, 'max_tokens': 9000,
           'md_tokens': 12000, 'method_chars': 9000, 'retrieval_rounds': 4, 'plan_tokens': 2800,
           'desc': '证据 60K、最长输出；用于 P0/复杂问题'},
}
DEFAULT_PROFILE = 'p2'
PROFILE_FOR_GRADE = {'P0': 'p0', 'P1': 'p1', 'P2': 'p2'}


class PreprocessError(RuntimeError):
    """User-fixable preprocessing problem (bad event time, no logs in window...)."""

SKILL_RULES = """你是资深车载终端/智慧屏测试工程师的辅助分析助手。必须遵守：
1. 测试只做“定界”，不做“定因”：代码级根因只能写“疑似/待开发确认”，不得替开发下结论。
2. 每条结论必须附证据（日志原文/行数/统计），没有证据就写“证据不足”，禁止编造日志行。
3. 区分“已验证事实 / 推断 / 待验证”，标注归属：测试已确认 / 待开发确认 / 待平台确认。
4. 先分层定界（L1 物理链路、L2 传输、L3 应用协议、L4 业务状态机、L5 平台/对端），每层给判定与证据。
5. 偶发问题必须找成功对照；无法对照就说明“无成功对照，不判定偶发/竞态”。
6. 只输出 JSON，不要输出 JSON 以外的文字。"""

LITE_SCHEMA = {
    "summary": "一句话定界结论（哪一层/哪一方/证据是什么）",
    "boundary": {"layer": "L1~L5", "side": "设备侧/平台侧/网络/待确认", "conclusion": "", "confidence": "高/中/低"},
    "timeline": [{"time": "", "event": "", "evidence": "日志原文或位置"}],
    "layers": [{"layer": "L1", "verdict": "已排除/异常/待确认", "evidence": ""}],
    "confirmed_by_test": ["测试已确认的事实（带证据）"],
    "suspected_mechanism": "疑似机制（待开发确认）：……",
    "pending": [{"item": "", "owner": "开发/平台/测试", "how": "建议的验证方法"}],
    "next_steps": ["下一步动作"],
    "handoff": "给开发的交接单（5 句话）",
}

FULL_EXTRA = {"report_md": "完整《测试问题分析报告》markdown，包含：现象与复现、证据清单、分层定界、成功/失败对照（如有）、疑似机制（标注待开发确认）、影响评估、待确认项与交接单、测试侧产出"}

HOT_WORDS = [
    'error', 'fail', 'warn', 'timeout', 'parse', 'invalid', '0x55', '8108',
    'ota', 'upgrade', 'disconnect', 'reset', 'incomplete', 'reject', 'refuse',
    'close', 'abort', 'retry', 'exception', 'assert',
    '错误', '失败', '超时', '异常', '拒绝', '断开', '重试', '无法', '不成功',
]


def log(msg):
    return '[%s] %s' % (datetime.now().strftime('%H:%M:%S'), msg)


def run_script(settings, args, timeout=300):
    python_exe = settings.get('python_exe') or sys.executable
    skill_dir = settings.get('skill_dir')
    script = os.path.join(skill_dir, 'scripts', args[0])
    cmd = [python_exe, script] + args[1:]
    env = dict(os.environ, PYTHONIOENCODING='utf-8')
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=timeout, env=env)
        return p.returncode, (p.stdout or '') + (p.stderr or '')
    except Exception as e:
        return -1, 'script failed: %s' % e


TIME_RE = re.compile(r'(\d{2}):(\d{2}):(\d{2})')


def slice_text_file(path, start_s, end_s, limit=20000):
    out = []
    total = 0
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            total += 1
            m = TIME_RE.search(line[:80])
            if not m:
                continue
            t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            if not (start_s <= t <= end_s):
                continue
            if len(out) < limit:
                out.append(line.rstrip('\n'))
    return out, total, len(out)


def window_from_case(case):
    return timeutil.window_seconds(case.get('event_time') or '', case.get('time_type') or 'pc')


def _fmt_window(start_s, end_s):
    start_s = max(0, int(start_s)) % 86400
    end_s = max(0, int(end_s)) % 86400
    return '%02d:%02d:%02d - %02d:%02d:%02d' % (
        start_s // 3600, start_s % 3600 // 60, start_s % 60,
        end_s // 3600, end_s % 3600 // 60, end_s % 60)


def _shift_window(start_s, end_s, delta):
    if not delta:
        return start_s, end_s
    ns = (start_s + delta) % 86400
    ne = (end_s + delta) % 86400
    return (ns, ne) if ns <= ne else (start_s, end_s)


def _detect_alignment(case, case_dir):
    info = {'samples': 0, 'offset_seconds': 0}
    for f in case.get('files', []):
        if f.get('kind') != 'log':
            continue
        src = os.path.join(case_dir, 'raw', f['name'])
        if os.path.exists(src):
            got = evidence_engine.detect_pc_device_offset(src)
            if (got.get('samples') or 0) >= 5:
                info = got
                break
    return info


def preprocess(case, settings, case_dir):
    """Convert RTF, slice logs, summarize pcap. Returns summary dict."""
    txt_dir = os.path.join(case_dir, 'txt')
    os.makedirs(txt_dir, exist_ok=True)
    window = window_from_case(case)
    if not window:
        raise PreprocessError(
            '问题时间格式无法识别（当前：%r）。请改成例如 “2026-11-24 18:47:21” 或 '
            '“2026年11月24日 18点47分21秒” 后重新预处理。' % (case.get('event_time') or ''))
    start_s, end_s, win_label = window
    time_type = case.get('time_type') or 'pc'
    alignment = _detect_alignment(case, case_dir)
    offset = alignment['offset_seconds'] if (alignment.get('samples') or 0) >= 5 else 0
    results = {'window': win_label, 'files': [], 'warnings': [],
               'alignment': alignment}

    for f in case.get('files', []):
        name = f['name']
        src = os.path.join(case_dir, 'raw', name)
        kind = f.get('kind')
        if not os.path.exists(src):
            results['warnings'].append('%s：原始文件不存在，已跳过' % name)
            continue
        info = {'name': name, 'kind': kind}
        # Per-file clock alignment: system logs use the PC prefix clock; serial
        # traces use the device clock. The problem time is authoritative for the
        # user-selected time_type, so shift only the other clock.
        f_start, f_end = start_s, end_s
        if offset:
            if time_type == 'device' and kind == 'log':
                f_start, f_end = _shift_window(start_s, end_s, offset)
            elif time_type == 'pc' and kind == 'rtf':
                f_start, f_end = _shift_window(start_s, end_s, -offset)
        if kind == 'rtf':
            out = os.path.join(txt_dir, name + '.txt')
            code, _ = run_script(settings, ['rtf_to_text.py', src, out])
            info['convert'] = 'ok' if code == 0 and os.path.exists(out) else 'fail'
            if info['convert'] == 'ok':
                lines, total, in_win = slice_text_file(out, f_start, f_end)
                slice_path = os.path.join(txt_dir, 'slice_' + name + '.txt')
                with open(slice_path, 'w', encoding='utf-8') as w:
                    w.write('\n'.join(lines))
                info.update(slice=slice_path, lines_total=total, lines_in_window=in_win)
            else:
                results['warnings'].append('%s：RTF 转文本失败，已跳过' % name)
        elif kind == 'log':
            lines, total, in_win = slice_text_file(src, f_start, f_end)
            slice_path = os.path.join(txt_dir, 'slice_' + name + '.txt')
            with open(slice_path, 'w', encoding='utf-8') as w:
                w.write('\n'.join(lines))
            info.update(slice=slice_path, lines_total=total, lines_in_window=in_win)
        elif kind == 'pcap':
            code, out = run_script(settings, ['pcap_triage.py', 'summary', src])
            p = os.path.join(txt_dir, 'pcap_' + name + '.txt')
            with open(p, 'w', encoding='utf-8') as w:
                w.write(out[:8000])
            info.update(pcap=p, ok=(code == 0))
        if kind in ('rtf', 'log') and (f_start, f_end) != (start_s, end_s):
            info['slice_window'] = _fmt_window(f_start, f_end)
        results['files'].append(info)

    for info in results['files']:
        if info.get('kind') in ('rtf', 'log') and (info.get('lines_total') or 0) > 0 \
                and not info.get('lines_in_window'):
            results['warnings'].append('%s：时间窗内没有日志行（总行数 %s）'
                                       % (info['name'], info.get('lines_total')))

    has_lines = any((f.get('lines_in_window') or 0) > 0 for f in results['files'])
    has_pcap = any(f.get('kind') == 'pcap' for f in results['files'])
    if not has_lines and not has_pcap:
        raise PreprocessError(
            '时间窗 %s 内没有日志行，请检查问题时间与日志时间是否一致、日志格式是否为 '
            '“时间前缀”格式。' % win_label)

    try:
        evidence, manifest = evidence_engine.build_evidence(case, case_dir, win_label, settings)
        if alignment.get('samples'):
            manifest['alignment'] = alignment
        with open(os.path.join(txt_dir, 'evidence_manifest.json'), 'w', encoding='utf-8') as w:
            json.dump(manifest, w, ensure_ascii=False, indent=2)
        results['evidence_version'] = manifest.get('version')
        results['evidence_manifest'] = evidence_engine.summary_for_ui(manifest)
        results['warnings'].extend(manifest.get('warnings') or [])
    except Exception as e:
        results['warnings'].append('证据引擎 v2 失败，已回退旧版：%s' % e)
        evidence, manifest = _build_evidence_legacy(case, case_dir, win_label)
        results['evidence_version'] = 'legacy'
        results['evidence_manifest'] = {'version': 'legacy', 'chars': len(evidence),
                                        'alignment': alignment}
    with open(os.path.join(txt_dir, 'evidence.txt'), 'w', encoding='utf-8') as w:
        w.write(evidence)
    results['evidence_chars'] = len(evidence)
    results['meta'] = {'chars': len(evidence), 'version': results['evidence_version']}
    return results


def extract_hot(text, max_hot=140, head=8, tail=8):
    lines = text.splitlines()
    hot = [ln for ln in lines if any(w in ln.lower() for w in HOT_WORDS)]
    parts = []
    if hot:
        parts.append('### 关键词命中（窗口内共 %d 行，取前 %d 行）' % (len(hot), min(max_hot, len(hot))))
        parts.extend(hot[:max_hot])
    else:
        parts.append('### 窗口内无关键词命中，取前 %d 行' % head)
    parts.append('### 窗口首 %d 行' % head)
    parts.extend(lines[:head])
    if len(lines) > head + tail:
        parts.append('### 窗口尾 %d 行' % tail)
        parts.extend(lines[-tail:])
    return '\n'.join(parts)


def _build_evidence_legacy(case, case_dir, window=''):
    """Old v1 evidence builder, kept as a fallback when v2 fails."""
    txt_dir = os.path.join(case_dir, 'txt')
    parts = []
    parts.append('## 案件\n标题：%s\n时间：%s（%s）\n时间窗：%s\n项目：%s\n模块：%s\n版本：%s\n分级：%s\n现象：%s\n' % (
        case.get('title', ''), case.get('event_time', ''), case.get('time_type', 'pc'), window,
        case.get('project', '-'), case.get('module', '-'), case.get('version', '-'),
        case.get('grade', 'P1'), case.get('symptom', '')))

    meta = []
    for f in case.get('files', []):
        meta.append('- %s（%s，%s 字节）' % (f['name'], f.get('kind'), f.get('size', 0)))
    parts.append('## 文件清单\n' + '\n'.join(meta))

    for f in case.get('files', []):
        kind = f.get('kind')
        if kind == 'rtf':
            p = os.path.join(txt_dir, 'slice_' + f['name'] + '.txt')
            title = '串口 trace 切片'
        elif kind == 'log':
            p = os.path.join(txt_dir, 'slice_' + f['name'] + '.txt')
            title = '系统日志切片'
        elif kind == 'pcap':
            p = os.path.join(txt_dir, 'pcap_' + f['name'] + '.txt')
            title = 'pcap 统计'
        else:
            continue
        if not os.path.exists(p):
            continue
        text = open(p, encoding='utf-8', errors='replace').read()
        seg = extract_hot(text) if kind in ('rtf', 'log') else text
        if len(seg) > 7000:
            seg = seg[:7000] + '\n...（已截断）'
        parts.append('## %s：%s\n%s' % (title, f['name'], seg))

    ev = '\n\n'.join(parts)
    if len(ev) > MAX_EVIDENCE_CHARS:
        ev = ev[:MAX_EVIDENCE_CHARS] + '\n...（证据总长已按 %d 字符截断）' % MAX_EVIDENCE_CHARS
    return ev, {'chars': len(ev)}


def build_messages(case, evidence, mode, knowledge_text='', method_text=''):
    schema = dict(LITE_SCHEMA)
    if mode == 'full':
        schema.update(FULL_EXTRA)
    knowledge_part = ''
    if knowledge_text:
        knowledge_part = (
            '\n\n=== 依据文档（知识库，可能引用） ===\n%s\n'
            '引用时请在结论中标注「依据：《文档标题》」；如果文档与日志矛盾，以日志证据为准。'
            % knowledge_text)
    user = (
        '请分析下面的车载终端问题，按 JSON 输出。\n'
        '输出 JSON 字段：\n%s\n\n'
        '要求：\n'
        '- boundary.conclusion 写“定界到 X 层 / 疑似 Y 机制 / 请 Z 方确认”；\n'
        '- 每条结论的 evidence 必须是证据原文片段或统计，不能编造；\n'
        '- 证据不足时明确写“证据不足”，并在 pending 里写缺什么；\n'
        '- handoff 用 5 句话：现象 / 已确认事实 / 已排除层 / 疑似机制 / 需要对方确认什么；\n'
        '- 只输出一个合法 JSON 对象：字符串内引号必须转义，不要 markdown/代码围栏/JSON 以外的文字；\n'
        '- 控制长度：timeline/layers/pending/confirmed_by_test 各不超过 5 条，每条 evidence ≤120 字。\n\n'
        '=== 证据 ===\n%s%s' % (json.dumps(schema, ensure_ascii=False, indent=2), evidence, knowledge_part)
    )
    return [
        {'role': 'system', 'content': method_text or SKILL_RULES},
        {'role': 'user', 'content': user},
    ]


def _brevity_note():
    return ('\n\n【重要】输出务必精简且严格合法：timeline/layers/pending/confirmed_by_test 各不超过 5 条；'
            '每条 evidence 不超过 120 字；只输出一个合法 JSON 对象，字符串内引号必须转义；'
            '不要 markdown、不要代码围栏、不要 JSON 以外的文字。')


def _repair_messages(raw):
    return [
        {'role': 'system',
         'content': '你是严格的 JSON 修复器。把用户给出的内容修复为一个合法的 JSON 对象，'
                    '只输出 JSON，不要解释、不要 markdown、不要代码围栏。保持原有信息，不要编造。'},
        {'role': 'user', 'content': '把下面内容修复为合法 JSON：\n\n' + (raw or '')[:6000]},
    ]


def profile_for_case(case):
    return PROFILE_FOR_GRADE.get(case.get('grade') or '', DEFAULT_PROFILE)


def profile_label(profile):
    return (PROFILES.get(profile) or PROFILES[DEFAULT_PROFILE])['label']


def _profile_cfg(profile):
    return PROFILES.get(profile or DEFAULT_PROFILE, PROFILES[DEFAULT_PROFILE])


def _load_method(settings, case, max_chars, enabled=True):
    if not enabled:
        return ''
    if os.environ.get('TRIAGE_METHOD_PACK') == '0':
        return ''
    try:
        skill_dir = settings.get('skill_dir') or os.environ.get('TRIAGE_SKILL_DIR') or ''
        text, _meta = skillpack.load_method_pack(skill_dir, case.get('module') or '',
                                                 max_chars=max_chars)
        return text
    except Exception:
        return ''


def _md_messages(case, evidence, knowledge_text='', method_text=''):
    system = (method_text or SKILL_RULES) + (
        '\n\n本轮先输出给人看的 Markdown 分析，不要输出 JSON。')
    knowledge_part = ''
    if knowledge_text:
        knowledge_part = '\n\n=== 依据文档（知识库，可能引用） ===\n%s\n' \
                         '引用时请标注「依据：《文档标题》」；文档与日志矛盾时以日志为准。' % knowledge_text
    user = (
        '请按 skill 方法分析下面的车载终端问题，输出《测试问题分析报告》Markdown。\n'
        '必须包含：\n'
        '1. 一句话定界结论（哪一层/哪一方/证据是什么；测试只做定界）\n'
        '2. 现象与影响（时间/版本/复现情况）\n'
        '3. 证据清单（带时间戳的日志原文，按文件分组）\n'
        '4. 时间线（关键事件按时间排序）\n'
        '5. 分层定界 L1~L5：每层写已排除/异常/待确认 + 证据\n'
        '6. 成功/失败对照（有则写差异；没有就写“无成功对照”）\n'
        '7. 疑似机制（待开发确认）、待验证项、需要补充的材料\n'
        '8. 给开发的交接单（5 句话）\n\n'
        '要求：结论要有证据原文；区分已验证事实/推断/待验证；不要编造日志行。\n'
        '报告长度控制在 8000 字以内；证据清单摘录关键行即可，不要整段复制日志。\n\n'
        '=== 证据 ===\n%s%s' % (evidence, knowledge_part)
    )
    return [{'role': 'system', 'content': system},
            {'role': 'user', 'content': user}]


def _json_messages(case, analysis_md, evidence, mode, md_empty=False):
    schema = dict(LITE_SCHEMA)
    if mode == 'full':
        schema.update(FULL_EXTRA)
    if md_empty:
        head = ('下面的 Markdown 分析为空（模型在思考阶段消耗完了输出预算）。请直接基于证据完成结构化分析；'
                '必须覆盖证据中出现的：0x8108、uOtaStep/uOtaState、0x55/uCmdID、nMsgId/ProcMappCmd、'
                'gbk/payload parse fail/nul；证据没有的点写“证据不足”，不要编造。')
    else:
        head = ('把下面已经生成的 Markdown 分析忠实转换为 JSON，不要遗漏信息、不要编造。'
                '同时必须覆盖证据中出现的：0x8108、uOtaStep/uOtaState、0x55/uCmdID、nMsgId/ProcMappCmd、'
                'gbk/payload parse fail/nul；没有的写“证据不足”。')
    user = (
        head + '\n\n输出 JSON 字段：\n%s\n\n'
        '=== Markdown 分析 ===\n%s\n\n'
        '=== 证据（供核对，勿编造） ===\n%s'
        % (json.dumps(schema, ensure_ascii=False, indent=2),
           (analysis_md or '（空）')[:12000], (evidence or '')[:22000]))
    return [{'role': 'system',
             'content': '你是严格的 JSON 结构化器。只输出一个合法 JSON 对象，不要 markdown、'
                        '不要代码围栏、不要解释；字符串内引号必须转义。'},
            {'role': 'user', 'content': user}]


def _analyze_profile(case, settings, case_dir, evidence, knowledge_text, profile, deadline,
                     progress_cb=None):
    """Two-phase analysis: Markdown report -> JSON structure. Returns (result, usage, chars)."""
    cfg = _profile_cfg(profile)
    mode = case.get('output_mode') or 'full'
    # Rebuild evidence with the profile's budget (preprocess uses the default cap).
    win = (case.get('preprocess') or {}).get('window') or ''
    if win and len(evidence) < cfg['evidence_chars']:
        try:
            rebuilt, manifest = evidence_engine.build_evidence(
                case, case_dir, win, settings,
                max_total_chars=cfg['evidence_chars'],
                max_file_chars=max(12000, cfg['evidence_chars'] // 2))
            if len(rebuilt) > len(evidence):
                evidence = rebuilt
        except Exception:
            pass
    method_text = _load_method(settings, case, cfg['method_chars'], enabled=True)
    attempts = []
    usage_total = {'prompt_tokens': 0, 'completion_tokens': 0}
    phases = []
    retrieval_stats = {'rounds': 0, 'queries': 0, 'hits': 0, 'errors': 0, 'chars': 0}

    def remaining():
        if deadline is None:
            return ANALYZE_TIMEOUT_SEC
        return max(0, int(deadline - time.time()))

    def notify(phase, message=''):
        if progress_cb:
            try:
                progress_cb(phase, message)
            except Exception:
                pass

    def call(msgs, tokens, phase, json_mode=True):
        rem = remaining()
        timeout = max(10, min(ANALYZE_TIMEOUT_SEC, rem - 5))
        kwargs = {}
        if progress_cb:
            def _delta(text, kind):
                try:
                    progress_cb('delta', '', text, kind)
                except Exception:
                    pass
            kwargs['on_delta'] = _delta
        content, u = ai.chat(settings, msgs, max_tokens=tokens, json_mode=json_mode,
                             timeout=timeout, **kwargs)
        u = u or {}
        for k in ('prompt_tokens', 'completion_tokens'):
            usage_total[k] += int(u.get(k) or 0)
        rec = {'phase': phase, 'max_tokens': tokens,
               'finish_reason': u.get('finish_reason'),
               'json_mode_used': u.get('json_mode_used')}
        attempts.append(rec)
        phases.append(dict(rec))
        return content, u

    # Bounded retrieval loop: model proposes a query plan, server executes it.
    retrieval_enabled = (settings.get('retrieval', True)
                         and os.environ.get('TRIAGE_RETRIEVAL', '1') != '0')
    max_rounds = int(cfg.get('retrieval_rounds') or 0)
    if retrieval_enabled and max_rounds and case.get('files'):
        file_names = [f['name'] for f in case.get('files', [])
                      if f.get('kind') in ('log', 'rtf', 'pcap')]
        previous = ''
        retrieval_parts = []
        for rnd in range(1, max_rounds + 1):
            if remaining() < ANALYZE_MIN_RETRY_SEC:
                break
            msgs = retrieval.plan_messages(case, file_names, evidence, rnd, max_rounds, previous)
            notify('retrieval_plan_%d' % rnd, '第 %d/%d 轮定向检索' % (rnd, max_rounds))
            try:
                content, u = call(msgs, cfg.get('plan_tokens', 1000),
                                  'retrieval_plan_%d' % rnd, json_mode=True)
                try:
                    plan = ai.parse_json(content, finish_reason=(u or {}).get('finish_reason'))
                except ai.AIJSONError:
                    if remaining() <= ANALYZE_MIN_RETRY_SEC:
                        raise
                    retry_msgs = [dict(m) for m in msgs]
                    retry_msgs[-1]['content'] += ('\n\n【重要】直接输出精简 JSON 查询计划，不要长篇推理；'
                                                  '最多 3 条查询。')
                    content, u = call(retry_msgs, int(cfg.get('plan_tokens', 1000) * 1.8),
                                      'retrieval_plan_%d_retry' % rnd, json_mode=True)
                    plan = ai.parse_json(content,
                                         finish_reason=(u or {}).get('finish_reason'))
            except Exception:
                retrieval_stats['errors'] += 1
                break
            clean, plan_errors = retrieval.normalize_plan(plan)
            if plan_errors:
                retrieval_stats['errors'] += 1
            if not clean.get('queries'):
                break
            rtext, stats = retrieval.execute_queries(case, case_dir, clean)
            for k in ('queries', 'hits', 'errors'):
                retrieval_stats[k] += int(stats.get(k) or 0)
            retrieval_stats['rounds'] = rnd
            retrieval_stats['chars'] += len(rtext)
            retrieval_parts.append(retrieval.overlay_text(rnd, clean, rtext))
            previous = rtext
            if clean.get('done'):
                break
        if retrieval_parts:
            extra = '\n\n'.join(retrieval_parts)
            evidence = evidence + '\n\n' + extra
            cap = int(cfg['evidence_chars']) + 20000
            if len(evidence) > cap:
                evidence = evidence[:cap] + '\n…（定向检索结果已按预算截断）'

    messages = _md_messages(case, evidence, knowledge_text, method_text)

    # Phase A: Markdown analysis (human-readable, streamable later).
    notify('analysis', '正在生成分析报告…')
    md, u = call(messages, cfg['md_tokens'], 'analysis', json_mode=False)
    md = md or ''
    md_reasoning = int((u or {}).get('reasoning_chars') or 0)
    # Reasoning models can spend the whole token budget on reasoning and return
    # an empty content; retry with a bigger budget and a "skip long reasoning" note.
    if (len(md.strip()) < 100 or (u or {}).get('finish_reason') == 'length') \
            and remaining() > ANALYZE_MIN_RETRY_SEC:
        retry = [dict(m) for m in messages]
        retry[-1]['content'] += ('\n\n【重要】直接输出最终报告，不要复述/展开推理过程；'
                                 '报告开头就是结论。若内容较长，优先保留结论、证据和分层定界。')
        bigger = max(int(cfg['md_tokens'] * 1.5), cfg['md_tokens'] + 3000)
        md2, u2 = call(retry, bigger, 'analysis_retry', json_mode=False)
        if md2 and len(md2.strip()) >= len(md.strip()):
            md = md2
            u = u2
    md_truncated = (u or {}).get('finish_reason') == 'length'
    md_empty = len(md.strip()) < 100
    md_reasoning += int((u or {}).get('reasoning_chars') or 0)

    # Phase B: structure the report as JSON.
    conv = _json_messages(case, md, evidence, mode, md_empty=md_empty)
    notify('json', '正在结构化 JSON…')
    raw = ''
    data = None
    last_err = None
    raw, u = call(conv, cfg['max_tokens'], 'json', json_mode=True)
    try:
        data = ai.parse_json(raw, finish_reason=(u or {}).get('finish_reason'))
    except ai.AIJSONError as e:
        last_err = e
        if (u or {}).get('finish_reason') == 'length' and remaining() > ANALYZE_MIN_RETRY_SEC:
            retry = [dict(m) for m in conv]
            retry[-1]['content'] += _brevity_note()
            raw, u = call(retry, int(cfg['max_tokens'] * 1.4), 'json_retry', json_mode=True)
            try:
                data = ai.parse_json(raw, finish_reason=(u or {}).get('finish_reason'))
            except ai.AIJSONError as e2:
                last_err = e2
        if data is None and raw and remaining() > ANALYZE_MIN_RETRY_SEC:
            raw, u = call(_repair_messages(raw),
                          min(2600, max(900, len(raw) // 2 + 300)),
                          'json_repair', json_mode=True)
            try:
                data = ai.parse_json(raw, finish_reason=(u or {}).get('finish_reason'))
                if isinstance(data, dict):
                    data['_json_repaired'] = True
            except ai.AIJSONError as e3:
                last_err = e3
        if data is None:
            err = last_err or ai.AIJSONError('模型返回不是合法 JSON', raw)
            err.raw = raw or err.raw
            err.meta = {
                'profile': profile, 'finish_reason': (u or {}).get('finish_reason'),
                'json_mode_used': (u or {}).get('json_mode_used'),
                'attempts': attempts, 'phases': phases,
                'usage': dict(usage_total), 'raw_chars': len(raw or ''),
                'analysis_md': (md or '')[:8000],
            }
            raise err
    if not isinstance(data, dict):
        err = ai.AIJSONError('模型返回的 JSON 不是对象（期望 {...}）', raw,
                             finish_reason=(u or {}).get('finish_reason'))
        err.meta = {'profile': profile, 'attempts': attempts, 'usage': dict(usage_total)}
        raise err
    data['analysis_md'] = md
    if not data.get('report_md'):
        data['report_md'] = md
    if md_truncated:
        data['_md_truncated'] = True
    if md_empty:
        data['_md_empty'] = True
    if not usage_total.get('prompt_tokens'):
        usage_total['prompt_tokens'] = (ai.estimate_tokens(method_text or SKILL_RULES)
                                        + ai.estimate_tokens(evidence))
    if not usage_total.get('completion_tokens'):
        usage_total['completion_tokens'] = ai.estimate_tokens(md) + ai.estimate_tokens(raw)
    usage = {
        'prompt_tokens': usage_total['prompt_tokens'],
        'completion_tokens': usage_total['completion_tokens'],
        'attempts': attempts,
        'phases': phases,
        'profile': profile,
        'profile_label': cfg['label'],
        'finish_reason': (u or {}).get('finish_reason'),
        'json_mode_used': (u or {}).get('json_mode_used'),
        'repaired': bool(data.get('_json_repaired')),
        'md_truncated': md_truncated,
        'md_empty': md_empty,
        'md_chars': len(md),
        'reasoning_chars': md_reasoning,
        'method_chars': len(method_text or ''),
        'evidence_chars': len(evidence),
        'retrieval': retrieval_stats,
    }
    return data, usage, len(evidence)


def analyze(case, settings, case_dir, knowledge_text='', deadline=None, profile=None,
            progress_cb=None):
    """Run one AI analysis with bounded retries. Returns (result, usage, evidence_chars).

    Retry policy (max 3 model calls total):
      1. normal call;
      2. if finish_reason=length -> retry once with bigger max_tokens + brevity note;
      3. if still not valid JSON -> one json-repair call; failure raises AIJSONError.
    """
    ev_path = os.path.join(case_dir, 'txt', 'evidence.txt')
    if not os.path.exists(ev_path):
        raise RuntimeError('证据尚未生成，请先执行预处理。')
    evidence = open(ev_path, encoding='utf-8', errors='replace').read()
    mode = case.get('output_mode') or 'lite'
    if profile:
        return _analyze_profile(case, settings, case_dir, evidence, knowledge_text,
                                profile, deadline, progress_cb=progress_cb)
    method_text = ''
    if settings.get('method_pack') or os.environ.get('TRIAGE_METHOD_PACK') == '1':
        try:
            skill_dir = settings.get('skill_dir') or os.environ.get('TRIAGE_SKILL_DIR') or ''
            method_text, _meta = skillpack.load_method_pack(skill_dir, case.get('module') or '')
        except Exception:
            method_text = ''
    messages = build_messages(case, evidence, mode, knowledge_text, method_text=method_text)
    max_tokens = MAX_TOKENS_FULL if mode == 'full' else MAX_TOKENS_LITE
    attempts = []
    usage_total = {'prompt_tokens': 0, 'completion_tokens': 0}
    last_usage = {}

    def remaining():
        if deadline is None:
            return ANALYZE_TIMEOUT_SEC
        return max(0, int(deadline - time.time()))

    def call(msgs, tokens):
        rem = remaining()
        timeout = max(10, min(ANALYZE_TIMEOUT_SEC, rem - 5))
        content, u = ai.chat(settings, msgs, max_tokens=tokens, json_mode=True, timeout=timeout)
        u = u or {}
        for k in ('prompt_tokens', 'completion_tokens'):
            usage_total[k] += int(u.get(k) or 0)
        attempts.append({'max_tokens': tokens, 'finish_reason': u.get('finish_reason'),
                         'json_mode_used': u.get('json_mode_used')})
        last_usage.update(u)
        return content, u

    content, u = call(messages, max_tokens)
    raw = content
    data = None
    last_err = None
    try:
        data = ai.parse_json(content, finish_reason=(u or {}).get('finish_reason'))
    except ai.AIJSONError as e:
        last_err = e
        if (u or {}).get('finish_reason') == 'length' and remaining() > ANALYZE_MIN_RETRY_SEC:
            retry_messages = [dict(m) for m in messages]
            retry_messages[-1]['content'] += _brevity_note()
            content, u = call(retry_messages, int(max_tokens * 1.6))
            raw = content
            try:
                data = ai.parse_json(content, finish_reason=(u or {}).get('finish_reason'))
            except ai.AIJSONError as e2:
                last_err = e2
        if data is None and raw and remaining() > ANALYZE_MIN_RETRY_SEC:
            content, u = call(_repair_messages(raw),
                              min(2200, max(900, len(raw) // 2 + 300)))
            raw = content
            try:
                data = ai.parse_json(content, finish_reason=(u or {}).get('finish_reason'))
                if isinstance(data, dict):
                    data['_json_repaired'] = True
            except ai.AIJSONError as e3:
                last_err = e3
        if data is None:
            err = last_err or ai.AIJSONError('模型返回不是合法 JSON', raw)
            err.raw = raw or err.raw
            err.meta = {
                'finish_reason': (u or {}).get('finish_reason'),
                'json_mode_used': (u or {}).get('json_mode_used'),
                'attempts': attempts,
                'usage': dict(usage_total),
                'raw_chars': len(raw or ''),
            }
            raise err
    if not isinstance(data, dict):
        err = ai.AIJSONError('模型返回的 JSON 不是对象（期望 {...}）', raw,
                             finish_reason=(u or {}).get('finish_reason'))
        err.meta = {'attempts': attempts, 'usage': dict(usage_total)}
        raise err
    if not usage_total.get('prompt_tokens'):
        usage_total['prompt_tokens'] = ai.estimate_tokens(SKILL_RULES) + ai.estimate_tokens(messages[1]['content'])
    if not usage_total.get('completion_tokens'):
        usage_total['completion_tokens'] = ai.estimate_tokens(raw)
    usage = {
        'prompt_tokens': usage_total['prompt_tokens'],
        'completion_tokens': usage_total['completion_tokens'],
        'attempts': attempts,
        'finish_reason': (u or {}).get('finish_reason'),
        'json_mode_used': (u or {}).get('json_mode_used'),
        'repaired': bool(data.get('_json_repaired')),
    }
    return data, usage, len(evidence)


def make_six_fields(case, result):
    """Build six-field case json content for xlsx export."""
    layers = result.get('layers') or []
    layer_txt = '\n'.join('- %s：%s（%s）' % (x.get('layer', ''), x.get('verdict', ''), (x.get('evidence') or '')[:120]) for x in layers) or '- 见报告'
    boundary = result.get('boundary') or {}
    pending = result.get('pending') or []
    pending_txt = '\n'.join('- %s（%s）：%s' % (x.get('item', ''), x.get('owner', ''), x.get('how', '')) for x in pending) or '- 无'
    return {
        '现象': case.get('symptom', '') or result.get('summary', ''),
        '影响': '（待补充影响评估）',
        '定位': '定界结论：%s\n层：%s / %s（置信度 %s）\n%s' % (
            boundary.get('conclusion', result.get('summary', '')),
            boundary.get('layer', '-'), boundary.get('side', '-'), boundary.get('confidence', '-'), layer_txt),
        '疑似机制（待开发确认）': result.get('suspected_mechanism', ''),
        '处理与验证': '处理：待开发确认与修复\n验证：修复后按复现步骤回归，并补充对应用例\n待确认：\n' + pending_txt,
        '复盘': '（待补充复盘：做对什么、踩了什么坑、沉淀了什么）',
    }


def mock_result(case, evidence, case_dir):
    """Demo result used when mock mode is on (no API call, zero tokens)."""
    n = len(evidence)
    return {
        'summary': '【演示模式】未调用 AI。证据包已生成（%d 字符），配置 API Key 后可生成真实分析。' % n,
        'boundary': {'layer': '-', 'side': '待确认',
                     'conclusion': '演示模式：请先配置模型 API Key，再点「AI 分析」',
                     'confidence': '低'},
        'timeline': [],
        'layers': [],
        'confirmed_by_test': ['预处理完成：时间窗 %s，证据 %d 字符' % (case.get('preprocess', {}).get('window', '-'), n)],
        'suspected_mechanism': '演示模式不生成疑似机制。',
        'pending': [{'item': '配置模型 API Key', 'owner': '测试', 'how': '到「设置」选择厂商、填写 Key 并测试连接'}],
        'next_steps': ['在设置页配置模型', '回到本页点「AI 分析」'],
        'handoff': '演示模式：配置 API Key 后可生成交接单。',
        'report_md': '# 演示模式\n\n未调用 AI。本页仅用于验证上传、预处理、导出等流程。',
    }
