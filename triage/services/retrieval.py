#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bounded retrieval loop (v1.1.2): the model proposes a JSON query plan, the
server executes only whitelisted, sandboxed queries over the case's slice files.

Security/robustness rules:
- only files listed on the case are addressable (no path traversal);
- only read-only operations: list_files / grep / context / state_sequence /
  protocol_stats / contrast;
- hard caps: <=6 queries/round, <=80 lines/query, <=2 context lines, <=120 regex
  chars, <=8000 chars of results/round;
- regex compile errors, unknown tools, bad files are returned to the model as
  textual errors instead of raising;
- if the model returns an unusable plan the caller simply proceeds with the
  deterministic evidence (retrieval is always optional).
"""
import json
import os
import re

from triage.services import evidence

TOOLS = {'list_files', 'grep', 'context', 'state_sequence', 'protocol_stats', 'contrast'}
MAX_QUERIES = 6
MAX_MATCHES = 80
MAX_PATTERN = 120
MAX_CONTEXT = 2
MAX_RESULT_CHARS = 8000
PROTOCOL_PATTERNS = ['0x8108', '0x55', 'uCmdID', 'nMsgId', 'ProcMappCmd', 'payload parse fail',
                     'gbk', 'utf8 invalid', 'uOtaStep', 'uOtaState']
STATE_RE = re.compile(r'uOta(?:Step|State)\s*[:=]?\s*(\d+)\s*(?:>>|->|→)\s*(\d+)', re.I)
SUCCESS_RE = re.compile(r'\bsuccess\b|\bsucceed\b|\bok\b|成功|完成', re.I)
FAIL_RE = re.compile(r'\bfail(?:ed|ure)?\b|失败|超时|timeout|invalid|错误|异常', re.I)
TIME_RE = re.compile(r'(\d{1,2}):(\d{2})(?::(\d{2}))?')


def plan_schema():
    return {
        'reasoning': '一句话说明本轮想验证什么',
        'done': 'false 表示还需要继续检索，true 表示证据已足够',
        'queries': [
            {'tool': 'grep', 'file': '系统日志文件名', 'pattern': '0x55|uCmdID',
             'max': 40, 'start': '18:46:00', 'end': '18:48:30'},
            {'tool': 'context', 'file': '系统日志文件名', 'line': 120, 'before': 1, 'after': 1},
            {'tool': 'state_sequence', 'file': '可选，留空表示全部文件'},
            {'tool': 'protocol_stats', 'file': '可选'},
            {'tool': 'contrast', 'file': '可选'},
        ],
        'limits': '每轮最多 6 条查询；grep 最多 80 行；pattern ≤120 字符；只读BUG切片文件',
    }


def plan_messages(case, file_names, evidence_head, round_no, max_rounds, previous='',
                  user_context=''):
    system = (
        '你是车载日志定位助手，当前处于「定向检索」阶段。请根据BUG信息、已有证据和上一轮检索结果，'
        '提出下一轮最值得查的查询，输出严格 JSON，不要 markdown/解释。\n'
        '不要长篇推理：直接给查询计划，查询条数尽量少（1~3 条），每条都要能直接执行。\n'
        '可用工具（只能查询BUG内的切片文件，服务端会执行）：\n'
        '- list_files：列出可查询文件\n'
        '- grep：按正则查行，可选 start/end（HH:MM:SS）时间过滤，max 默认 40\n'
        '- context：读取某行的上下文（file + line + before/after，前后最多 2 行）\n'
        '- state_sequence：提取 uOtaStep/uOtaState 状态跳变\n'
        '- protocol_stats：统计 0x8108/0x55/uCmdID/nMsgId/ProcMappCmd/payload parse fail/gbk 等出现次数并取样\n'
        '- contrast：成功/失败关键词对照取样\n'
        '注意：不要尝试读取BUG以外的文件；查询失败会在结果里给出错误，可以调整后重试。\n'
        '输出 JSON 格式：\n%s' % json.dumps(plan_schema(), ensure_ascii=False, indent=2))
    case_brief = (
        '标题：%s\n时间：%s（%s）时间窗：%s\n项目/模块：%s / %s\n分级：%s\n现象：%s\n'
        '可用文件：%s\n'
        % (case.get('title', ''), case.get('event_time', ''), case.get('time_type', 'pc'),
           (case.get('preprocess') or {}).get('window', ''),
           case.get('project', '-'), case.get('module', '-'), case.get('grade', 'P1'),
           case.get('symptom', ''), ', '.join(file_names)))
    user = case_brief
    if previous:
        user += '\n=== 上一轮检索结果 ===\n' + previous[-6000:]
    if user_context:
        user += ('\n=== 用户补充信息/方向（待验证假设，不得当证据；优先围绕它设计查询） ===\n'
                 + user_context[:3000])
    user += '\n=== 当前证据摘要（前 8000 字符） ===\n' + (evidence_head or '')[:8000]
    user += '\n\n请输出第 %d/%d 轮查询计划 JSON。' % (round_no, max_rounds)
    return [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]


def _case_files(case):
    out = {}
    for f in case.get('files', []):
        if f.get('kind') in ('log', 'rtf', 'pcap'):
            out[f['name']] = f
    return out


def _path_for(case_dir, name, kind):
    txt_dir = os.path.join(case_dir, 'txt')
    if kind == 'pcap':
        return os.path.join(txt_dir, 'pcap_' + name + '.txt')
    return os.path.join(txt_dir, 'slice_' + name + '.txt')


def _read_lines(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return [ln.rstrip('\n\r') for ln in f]
    except Exception:
        return None


def _time_filter(q):
    start = end = None
    for key in ('start', 'end'):
        raw = str(q.get(key) or '').strip()
        if not raw:
            continue
        m = TIME_RE.search(raw)
        if m:
            sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3) or 0)
            if key == 'start':
                start = sec
            else:
                end = sec
    return start, end


def _line_ok(secs, start, end):
    if start is None and end is None:
        return True
    if secs is None:
        return False
    return (start is None or secs >= start) and (end is None or secs <= end)


def normalize_plan(plan):
    """Validate a model-proposed plan. Returns (clean_plan, errors)."""
    errors = []
    if not isinstance(plan, dict):
        return {'queries': [], 'done': True, 'reasoning': ''}, ['计划不是 JSON 对象']
    raw_queries = plan.get('queries')
    if not isinstance(raw_queries, list):
        raw_queries = []
        errors.append('queries 不是数组')
    queries = []
    for raw in raw_queries[:MAX_QUERIES]:
        if not isinstance(raw, dict):
            errors.append('查询不是对象')
            continue
        tool = str(raw.get('tool') or '').strip().lower()
        if tool not in TOOLS:
            errors.append('未知工具：%s' % tool)
            continue
        q = {'tool': tool, 'file': str(raw.get('file') or '').strip(),
             'note': str(raw.get('note') or '')[:120]}
        if q['file'] and ('/' in q['file'] or '\\' in q['file'] or '..' in q['file']):
            errors.append('不允许路径：%s' % q['file'])
            continue
        if tool in ('grep', 'context'):
            if not q['file']:
                errors.append('%s 缺少 file' % tool)
                continue
        if tool == 'grep':
            pattern = str(raw.get('pattern') or '').strip()
            if not pattern:
                errors.append('grep 缺少 pattern')
                continue
            if len(pattern) > MAX_PATTERN:
                errors.append('pattern 超过 %d 字符' % MAX_PATTERN)
                continue
            try:
                re.compile(pattern, re.I)
            except re.error as e:
                errors.append('pattern 非法：%s' % e)
                continue
            q['pattern'] = pattern
            try:
                q['max'] = max(1, min(MAX_MATCHES, int(raw.get('max') or 40)))
            except Exception:
                q['max'] = 40
            try:
                q['before'] = max(0, min(MAX_CONTEXT, int(raw.get('before') or 0)))
                q['after'] = max(0, min(MAX_CONTEXT, int(raw.get('after') or 0)))
            except Exception:
                q['before'] = q['after'] = 0
            start, end = _time_filter(raw)
            if start is not None:
                q['start'] = start
            if end is not None:
                q['end'] = end
        if tool == 'context':
            try:
                q['line'] = max(1, int(raw.get('line') or 0))
            except Exception:
                errors.append('context 缺少 line')
                continue
            try:
                q['before'] = max(0, min(MAX_CONTEXT, int(raw.get('before') or 1)))
                q['after'] = max(0, min(MAX_CONTEXT, int(raw.get('after') or 1)))
            except Exception:
                q['before'] = q['after'] = 1
        queries.append(q)
    return {'queries': queries, 'done': bool(plan.get('done')),
            'reasoning': str(plan.get('reasoning') or '')[:400]}, errors


def execute_queries(case, case_dir, plan, budget=MAX_RESULT_CHARS):
    """Execute a normalized plan. Returns (text, stats)."""
    files = _case_files(case)
    lines_cache = {}
    out = []
    used = 0
    stats = {'queries': 0, 'hits': 0, 'errors': 0}

    def add(text):
        nonlocal used
        if used >= budget:
            return False
        text = text[:max(0, budget - used)]
        out.append(text)
        used += len(text)
        return True

    for idx, q in enumerate(plan.get('queries') or [], 1):
        if used >= budget:
            add('…（本轮检索结果已达 %d 字符上限，剩余查询未执行）' % budget)
            break
        tool = q['tool']
        stats['queries'] += 1
        header = '### 查询%d tool=%s' % (idx, tool)
        stats_text = ''
        if tool == 'list_files':
            stats_text = '\n'.join('- %s（%s）' % (n, f.get('kind')) for n, f in files.items())
            add(header + '\n' + (stats_text or '（无文件）'))
            continue
        name = q.get('file') or ''
        info = files.get(name)
        if not info:
            stats['errors'] += 1
            add(header + '\n错误：文件不存在或未被BUG引用：%s（可用：%s）'
                % (name, ', '.join(files.keys()) or '无'))
            continue
        path = _path_for(case_dir, name, info.get('kind'))
        if name not in lines_cache:
            lines_cache[name] = _read_lines(path)
        lines = lines_cache[name]
        if lines is None:
            stats['errors'] += 1
            add(header + '\n错误：切片文件不可读（请先预处理）：%s' % name)
            continue

        if tool == 'grep':
            try:
                rx = re.compile(q['pattern'], re.I)
            except re.error as e:
                stats['errors'] += 1
                add(header + '\n错误：pattern 非法：%s' % e)
                continue
            start = q.get('start')
            end = q.get('end')
            hits = []
            for i, line in enumerate(lines):
                if not rx.search(line):
                    continue
                if not _line_ok(evidence.line_seconds(line), start, end):
                    continue
                hits.append(i)
                if len(hits) >= q['max']:
                    break
            stats['hits'] += len(hits)
            seg = [header + ' file=%s pattern=%s 命中=%d' % (name, q['pattern'], len(hits))]
            if not hits:
                seg.append('（无命中，可换关键词/扩大时间范围）')
            else:
                shown = []
                for i in hits:
                    lo = max(0, i - q.get('before', 0))
                    hi = min(len(lines), i + q.get('after', 0) + 1)
                    for j in range(lo, hi):
                        shown.append('%06d: %s' % (j + 1, evidence._clip_line(lines[j], 300)))
                seg.append('\n'.join(shown))
            add('\n'.join(seg))
            continue

        if tool == 'context':
            i = q['line'] - 1
            lo = max(0, i - q['before'])
            hi = min(len(lines), i + q['after'] + 1)
            stats['hits'] += hi - lo
            add(header + ' file=%s line=%d\n%s' % (
                name, q['line'], '\n'.join('%06d: %s' % (j + 1, evidence._clip_line(lines[j], 300))
                                           for j in range(lo, hi))))
            continue

        if tool == 'state_sequence':
            seen = set()
            seg = [header + ' file=%s' % (name or '全部')]
            for fn, info2 in files.items():
                if name and fn != name:
                    continue
                ls = lines if fn == name else lines_cache.get(fn)
                if ls is None:
                    ls = lines_cache[fn] = _read_lines(_path_for(case_dir, fn, info2.get('kind')))
                for line in ls or []:
                    m = STATE_RE.search(line)
                    if not m:
                        continue
                    key = (m.group(1), m.group(2), fn)
                    if key in seen:
                        continue
                    seen.add(key)
                    seg.append('[%s] %s' % (fn, evidence._clip_line(line, 280)))
                    if len(seg) > 25:
                        break
            stats['hits'] += len(seg) - 1
            add('\n'.join(seg))
            continue

        if tool == 'protocol_stats':
            seg = [header + ' file=%s' % name]
            for pat in PROTOCOL_PATTERNS:
                cnt = sum(1 for line in lines if pat.lower() in line.lower())
                if not cnt:
                    continue
                seg.append('- %s: %d 次' % (pat, cnt))
                samples = [evidence._clip_line(line, 260) for line in lines
                           if pat.lower() in line.lower()][:2]
                seg.extend('    ' + s for s in samples)
            add('\n'.join(seg))
            continue

        if tool == 'contrast':
            oks, fails = [], []
            for line in lines:
                if SUCCESS_RE.search(line):
                    oks.append(evidence._clip_line(line, 260))
                elif FAIL_RE.search(line):
                    fails.append(evidence._clip_line(line, 260))
            stats['hits'] += len(oks) + len(fails)
            seg = [header + ' file=%s' % name]
            if oks:
                seg.append('成功/OK 样本：')
                seg.extend('  ' + x for x in oks[:6])
            if fails:
                seg.append('失败/异常 样本：')
                seg.extend('  ' + x for x in fails[:6])
            if not oks and not fails:
                seg.append('（无成功/失败关键词）')
            add('\n'.join(seg))
            continue

    return '\n\n'.join(out) or '（本轮没有可执行查询）', stats


def overlay_text(round_no, plan, result_text):
    reasoning = (plan or {}).get('reasoning') or ''
    return ('## 定向检索结果（第 %d 轮）%s\n%s'
            % (round_no, ('：' + reasoning) if reasoning else '', result_text))
