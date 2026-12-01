#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Evidence engine v2: event-centred, pattern-driven evidence selection.

Why v2: the v1 engine took the *first* N lines matching generic hot words, so a
long time window filled the quota with early noise and the incident lines after
the problem time never reached the model. v2:

- classifies lines by domain pattern groups (OTA state machine, protocol pairs,
  parse errors, network, download, generic errors, success/fail);
- scores candidates by category priority + distance to the problem time +
  state-transition bonus (critical domain tokens get an extra boost);
- takes per-category quotas plus top-scored fill, adds context lines, keeps
  chronological order and a hard character budget;
- adds clock alignment (PC prefix vs device date inside the same line), state
  machine sequence, success/fail contrast hints, per-category statistics and a
  manifest that is surfaced in the UI (so the user can see what was selected).
"""
import json
import os
import re
from collections import OrderedDict, defaultdict

from triage import timeutil

EVIDENCE_VERSION = 'v2'
MAX_EVIDENCE_CHARS = int(os.environ.get('TRIAGE_MAX_EVIDENCE_CHARS', '32000'))
MAX_FILE_EVIDENCE_CHARS = int(os.environ.get('TRIAGE_MAX_FILE_EVIDENCE_CHARS', '14000'))
MAX_EVIDENCE_LINES = int(os.environ.get('TRIAGE_MAX_EVIDENCE_LINES', '900'))

# (key, priority, label, regex). priority 1 = core incident evidence.
PATTERN_GROUPS = OrderedDict([
    ('ota_state', (1, 'OTA 状态机', re.compile(
        r'uOtaStep|uOtaState|OtaStep|OtaState|等待用户确认|wait.{0,12}confirm|'
        r'强制升级|升级任务|upgrade.{0,12}(state|step)', re.I))),
    ('ota_protocol', (1, 'OTA 协议交互', re.compile(
        r'0x8108|0x55\b|0x810[0-9a-f]|uCmdID|nMsgId|ProcMappCmd|VA_COCKPIT|'
        r'COCKPIT\s*=>\s*UI|qml_msg_activity_center|MAPP\s*=>|0x8109|0x0001', re.I))),
    ('parse_error', (1, '编解码/解析异常', re.compile(
        r'payload parse fail|parse fail|MessageCodec|gbk|utf8|invalid nul|nul=|'
        r'no header found|decode.{0,8}fail|incomplete frame', re.I))),
    ('download', (1, '下载/文件', re.compile(
        r'download|file_download_url|fileSize|fileSize:|md5|md5Value|HTTP[^\n]{0,20}206|'
        r'进度|下载|升级包|\.yet|\.bin', re.I))),
    ('network', (2, '网络/TBox 链路', re.compile(
        r'oemTbox|TBox|ICMP|GPRS|connect|disconnect|errno|RST|timeout|超时|断开|重连', re.I))),
    ('error', (2, '错误/警告', re.compile(
        r'\bERROR\b|\bWARN\b|\bfail(ed|ure)?\b|invalid|exception|错误|失败|异常|拒绝', re.I))),
    ('success_fail', (3, '成功/失败标记', re.compile(
        r'\bsuccess\b|\bsucceed\b|\bok\b|成功|失败|完成', re.I))),
])

# Tokens whose presence is decisive for the incident narrative.
CRITICAL_TOKENS = [
    '0x8108', '0x55', 'ucmdid', 'msgid', 'procmappcmd', 'va_cockpit',
    'cockpit=>ui', 'qml_msg_activity_center', 'payload parse fail', 'gbk',
    'utf8 invalid', 'invalid nul', 'uotastep', 'uotastate', 'nmsgid',
    'nmsgid', 'mapp=>', 'ma=>va_cockpit',
]

TS_BRACKET_RE = re.compile(r'^\[(\d{1,2}):(\d{2}):(\d{2})(?:[:.,](\d{1,3}))?\]')
TS_ANY_RE = re.compile(r'(\d{2}):(\d{2}):(\d{2})')
TS_RTF_RE = re.compile(r'^(\d+)\t[^\t]*?\b(\d{2}):(\d{2}):(\d{2})\b')
PREFIX_RE = re.compile(r'^\[(\d{1,2}):(\d{2}):(\d{2})')
INNER_DATE_RE = re.compile(r'(20\d{2})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})')
STATE_RE = re.compile(
    r'uOta(?:Step|State)\s*[:=]?\s*(\d+)\s*(?:>>|->|→)\s*(\d+)', re.I)


def _clip_line(line, limit=360):
    line = (line or '').rstrip('\n\r')
    return line if len(line) <= limit else line[:limit] + '…'


def line_seconds(line):
    """Seconds-of-day parsed from a slice line (system log prefix or RTF time)."""
    m = TS_BRACKET_RE.match(line)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    m = TS_RTF_RE.match(line)
    if m:
        return int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4))
    m = TS_ANY_RE.search(line[:90])
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return None


def _distance(a, b):
    if a is None or b is None:
        return None
    d = abs(a - b)
    if d > 12 * 3600:
        d = 24 * 3600 - d
    return d


def _proximity_bonus(d):
    if d is None:
        return 0
    if d <= 30:
        return 120
    if d <= 60:
        return 90
    if d <= 120:
        return 60
    if d <= 300:
        return 30
    return 0


def _match_categories(line):
    low = line.lower()
    cats = []
    bonus = 0
    for key, (_prio, _label, rx) in PATTERN_GROUPS.items():
        if rx.search(line):
            cats.append(key)
    if any(tok in low for tok in CRITICAL_TOKENS):
        bonus += 160
    return cats, bonus


def _score_line(line, secs, event_sec):
    cats, bonus = _match_categories(line)
    if not cats:
        return 0, []
    score = 0
    for key in cats:
        prio = PATTERN_GROUPS[key][0]
        score += 100 if prio == 1 else (60 if prio == 2 else 30)
    score += bonus
    d = _distance(secs, event_sec)
    score += _proximity_bonus(d)
    if STATE_RE.search(line):
        score += 180
    elif re.search(r'uOta(?:Step|State)', line, re.I):
        score += 80
    return score, cats


def detect_pc_device_offset(path, max_samples=3000):
    """Estimate PC prefix time - device date/time inside the same line (seconds)."""
    deltas = []
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                m1 = PREFIX_RE.match(line)
                if not m1:
                    continue
                m2 = INNER_DATE_RE.search(line[:220])
                if not m2:
                    continue
                p = int(m1.group(1)) * 3600 + int(m1.group(2)) * 60 + int(m1.group(3))
                d = int(m2.group(4)) * 3600 + int(m2.group(5)) * 60 + int(m2.group(6))
                delta = p - d
                if delta > 12 * 3600:
                    delta -= 24 * 3600
                elif delta < -12 * 3600:
                    delta += 24 * 3600
                deltas.append(delta)
                if len(deltas) >= max_samples:
                    break
    except Exception:
        return {'samples': 0, 'offset_seconds': 0}
    if len(deltas) < 5:
        return {'samples': len(deltas), 'offset_seconds': 0}
    deltas.sort()
    return {'samples': len(deltas), 'offset_seconds': deltas[len(deltas) // 2]}


def _read_lines(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return [ln.rstrip('\n\r') for ln in f]
    except Exception:
        return []


def _select(lines, event_sec, max_lines, max_chars):
    """Choose incident-centred lines. Returns (indices, category_counts, totals)."""
    scored = {}
    cat_candidates = defaultdict(list)
    for i, line in enumerate(lines):
        secs = line_seconds(line)
        score, cats = _score_line(line, secs, event_sec)
        if not cats:
            continue
        scored[i] = score
        for cat in cats:
            cat_candidates[cat].append((score, i))
    selected = set()
    for key, (prio, _label, _rx) in PATTERN_GROUPS.items():
        cap = 36 if prio == 1 else (18 if prio == 2 else 6)
        for _score, i in sorted(cat_candidates.get(key, []), reverse=True)[:cap]:
            selected.add(i)
    for i, _score in sorted(scored.items(), key=lambda kv: kv[1], reverse=True):
        if len(selected) >= max_lines:
            break
        selected.add(i)
    for i in (0, 1, 2, len(lines) - 3, len(lines) - 2, len(lines) - 1):
        if 0 <= i < len(lines):
            selected.add(i)
    # context lines around selected incident lines
    ordered = sorted(selected)
    with_ctx = set(ordered)
    for i in ordered:
        for j in (i - 1, i + 1):
            if 0 <= j < len(lines):
                with_ctx.add(j)
    final = []
    chars = 0
    seen_final = set()

    def add_line(i):
        nonlocal chars
        if i in seen_final or not (0 <= i < len(lines)):
            return
        ln = _clip_line(lines[i])
        if chars + len(ln) + 1 > max_chars:
            return
        seen_final.add(i)
        final.append(i)
        chars += len(ln) + 1

    # 1) per-category quotas: guarantee coverage before filling by score
    for key, (prio, _label, _rx) in PATTERN_GROUPS.items():
        cap = 14 if prio == 1 else 6
        for _score, i in sorted(cat_candidates.get(key, []), reverse=True)[:cap]:
            add_line(i)
    # 2) all critical-token lines (the incident narrative) by score
    crit = [i for i in scored if any(tok in lines[i].lower() for tok in CRITICAL_TOKENS)]
    for i in sorted(crit, key=lambda x: -scored[x])[:40]:
        add_line(i)
    # 3) remaining high-score candidates
    for i, _score in sorted(scored.items(), key=lambda kv: kv[1], reverse=True):
        if len(final) >= max_lines:
            break
        add_line(i)
    # 4) window head/tail and context of selected incident lines
    for i in [0, 1, 2, len(lines) - 3, len(lines) - 2, len(lines) - 1]:
        add_line(i)
    for i in list(final):
        for j in (i - 1, i + 1):
            add_line(j)
    final.sort()
    counts = {key: len(cat_candidates.get(key, [])) for key in PATTERN_GROUPS}
    chosen = {key: sum(1 for i in final if key in _match_categories(lines[i])[0])
              for key in PATTERN_GROUPS}
    return final, counts, chosen, chars


def _format_stats(per_file):
    out = ['## 检索命中统计（v2 事件中心选证）']
    for f in per_file:
        if f['kind'] == 'pcap':
            continue
        out.append('- %s（%s）：窗口 %d 行；命中 %d 行；选入 %d 行' % (
            f['name'], '串口 trace' if f['kind'] == 'rtf' else '系统日志',
            f['lines'], f['matched'], f['selected']))
        parts = []
        for key, (prio, label, _rx) in PATTERN_GROUPS.items():
            if f['window_counts'].get(key):
                parts.append('%s %d/%d' % (label, f['window_counts'][key], f['chosen_counts'].get(key, 0)))
        if parts:
            out.append('  - ' + '；'.join(parts))
    return '\n'.join(out)


def _state_sequence(all_lines):
    """Extract state-machine transition lines from all selected/line files."""
    seen = set()
    out = []
    for name, lines in all_lines:
        for line in lines:
            m = STATE_RE.search(line)
            if not m:
                continue
            key = (m.group(1), m.group(2))
            if key in seen:
                continue
            seen.add(key)
            out.append('[%s] %s' % (name, _clip_line(line, 300)))
            if len(out) >= 40:
                return out
    return out


def _contrast_lines(all_lines):
    ok_re = re.compile(r'\bsuccess\b|\bsucceed\b|\bok\b|成功', re.I)
    fail_re = re.compile(r'\bfail(?:ed|ure)?\b|失败|超时|timeout|invalid|错误', re.I)
    oks, fails = [], []
    for name, lines in all_lines:
        for line in lines:
            if ok_re.search(line):
                oks.append('[%s] %s' % (name, _clip_line(line, 260)))
            elif fail_re.search(line):
                fails.append('[%s] %s' % (name, _clip_line(line, 260)))
    return oks[:12], fails[:12]


def build_evidence(case, case_dir, window='', settings=None, max_total_chars=None,
                   max_file_chars=None):
    """Build v2 evidence text + manifest. Never raises for missing optional data."""
    total_cap = max_total_chars or MAX_EVIDENCE_CHARS
    file_cap = max_file_chars or MAX_FILE_EVIDENCE_CHARS
    txt_dir = os.path.join(case_dir, 'txt')
    event_dt = timeutil.parse_event_time(case.get('event_time') or '')
    event_sec = None
    if event_dt:
        dt = event_dt[0]
        event_sec = dt.hour * 3600 + dt.minute * 60 + dt.second
    header = (
        '## BUG\n标题：%s\n时间：%s（%s）\n时间窗：%s\n项目：%s\n模块：%s\n版本：%s\n分级：%s\n现象：%s\n'
        % (case.get('title', ''), case.get('event_time', ''), case.get('time_type', 'pc'), window,
           case.get('project', '-'), case.get('module', '-'), case.get('version', '-'),
           case.get('grade', 'P1'), case.get('symptom', '')))
    file_lines = []
    per_file = []
    for f in case.get('files', []):
        name = f['name']
        kind = f.get('kind')
        if kind == 'rtf':
            path = os.path.join(txt_dir, 'slice_' + name + '.txt')
        elif kind == 'log':
            path = os.path.join(txt_dir, 'slice_' + name + '.txt')
        elif kind == 'pcap':
            path = os.path.join(txt_dir, 'pcap_' + name + '.txt')
        else:
            continue
        if not os.path.exists(path):
            continue
        if kind == 'pcap':
            text = _read_lines(path)
            pcap_text = '\n'.join(_clip_line(x, 300) for x in text[:120])
            per_file.append({'name': name, 'kind': 'pcap', 'lines': len(text), 'matched': 0,
                             'selected': 0, 'chars': len(pcap_text),
                             'window_counts': {}, 'chosen_counts': {}, 'text': pcap_text})
            continue
        lines = _read_lines(path)
        idx, counts, chosen, chars = _select(lines, event_sec, MAX_EVIDENCE_LINES,
                                             file_cap)
        selected_set = set(idx)
        per_file.append({'name': name, 'kind': kind, 'lines': len(lines),
                         'matched': sum(counts.values()), 'selected': len(idx),
                         'chars': chars, 'window_counts': counts, 'chosen_counts': chosen,
                         'indices': idx,
                         'text': '\n'.join(_clip_line(lines[i]) for i in idx)})
        file_lines.append((name, [lines[i] for i in idx]))

    manifest = {
        'version': EVIDENCE_VERSION,
        'window': window,
        'event_seconds': event_sec,
        'alignment': {'samples': 0, 'offset_seconds': 0},
        'files': [{k: v for k, v in f.items() if k not in ('indices', 'text')} for f in per_file],
        'categories': {key: {'label': PATTERN_GROUPS[key][1],
                             'window': sum(f['window_counts'].get(key, 0) for f in per_file if 'window_counts' in f),
                             'selected': sum(f['chosen_counts'].get(key, 0) for f in per_file if 'chosen_counts' in f)}
                       for key in PATTERN_GROUPS},
        'missing': [],
        'warnings': [],
    }
    # clock alignment (from system log slice lines if available)
    for f in case.get('files', []):
        if f.get('kind') != 'log':
            continue
        p = os.path.join(case_dir, 'raw', f['name'])
        if os.path.exists(p):
            info = detect_pc_device_offset(p)
            if info['samples'] >= 5:
                manifest['alignment'] = info
                break

    parts = [header]
    parts.append('## 文件清单\n' + '\n'.join(
        '- %s（%s，%s 字节）' % (f['name'], f.get('kind'), f.get('size', 0))
        for f in case.get('files', [])))
    al = manifest['alignment']
    if al.get('samples'):
        parts.append('## 时钟对齐\n- 系统日志行首 PC 时间 - 行内设备时间 = %+d 秒（样本 %d）'
                     % (al['offset_seconds'], al['samples']))
    parts.append(_format_stats(per_file))
    for f in per_file:
        if f['kind'] == 'pcap':
            if f['text']:
                parts.append('## pcap 统计：%s\n%s' % (f['name'], f['text']))
            continue
        title = '串口 trace 切片' if f['kind'] == 'rtf' else '系统日志切片'
        parts.append('## %s：%s\n（窗口内 %d 行；按事件中心+分类配额选入 %d 行）\n%s'
                     % (title, f['name'], f['lines'], f['selected'], f['text']))
    states = _state_sequence(file_lines)
    if states:
        parts.append('## 状态机序列（uOtaStep/uOtaState）\n' + '\n'.join(states))
    else:
        manifest['missing'].append('未发现 uOtaStep/uOtaState 状态跳变行')
    oks, fails = _contrast_lines(file_lines)
    if oks or fails:
        seg = ['## 成功/失败对照线索']
        if oks:
            seg.append('### 成功/OK 相关\n' + '\n'.join(oks))
        if fails:
            seg.append('### 失败/异常相关\n' + '\n'.join(fails))
        if not (oks and fails):
            manifest['missing'].append('只有成功或只有失败样本，无法做成功/失败对照')
        parts.append('\n'.join(seg))
    else:
        manifest['missing'].append('未发现成功/失败关键词，无法做对照')
    if not any(f['kind'] == 'pcap' for f in per_file):
        manifest['missing'].append('无 pcap 抓包，传输层结论只能写推断')
        manifest['warnings'].append('建议补充 pcap 以确认 L2/L3 层')
    if not any(f['window_counts'].get('parse_error') for f in per_file if 'window_counts' in f):
        manifest['missing'].append('未命中编解码/解析异常关键词')
    if manifest['missing']:
        parts.append('## 缺失/待确认\n' + '\n'.join('- ' + x for x in manifest['missing']))

    text = '\n\n'.join(parts)
    if len(text) > total_cap:
        text = text[:total_cap] + '\n...（证据总长已按 %d 字符截断）' % total_cap
    manifest['chars'] = len(text)
    manifest['limit'] = total_cap
    return text, manifest


def summary_for_ui(manifest):
    """Compact manifest subset safe to store on the case document."""
    if not manifest:
        return {}
    return {
        'version': manifest.get('version'),
        'chars': manifest.get('chars'),
        'alignment': manifest.get('alignment'),
        'categories': {k: v for k, v in (manifest.get('categories') or {}).items() if v.get('window')},
        'files': [{'name': f.get('name'), 'kind': f.get('kind'), 'lines': f.get('lines'),
                   'selected': f.get('selected')} for f in manifest.get('files') or []],
        'missing': manifest.get('missing') or [],
    }
