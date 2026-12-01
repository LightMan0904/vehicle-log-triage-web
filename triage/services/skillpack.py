#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Load the vehicle-log-triage skill method (SKILL.md + selected references).

The webapp used to ship a one-paragraph condensed prompt; DSH-side analysis has
the full method available (hard gates, P0/P1/P2 depth, six-step flow, layer
table, success/failure contrast, output rules). This module builds a bounded
method pack from the configured skill directory so the analysis prompt can use
the real method without dumping all 17 KB blindly.
"""
import os
import re

DEFAULT_SECTIONS = [
    '0. 硬门槛', '2. 分析深度分级', '5. 六步流程', '6. 指纹速查表',
    '8. 输出规范', '9. 交付前自检', '10. 常见坑', '11. 交接给开发',
]
DEFAULT_MAX_CHARS = 7000
_cache = {}


def _split_sections(markdown):
    """Split markdown by '## ' headings -> OrderedDict(title -> content incl heading)."""
    parts = re.split(r'(?m)^## ', markdown or '')
    out = {}
    if parts:
        head = parts[0]
        if head.strip():
            out['__intro__'] = head.strip()
    for chunk in parts[1:]:
        lines = chunk.splitlines()
        title = (lines[0] if lines else '').strip()
        out[title] = '## ' + chunk.strip()
    return out


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read()
    except Exception:
        return ''


def load_method_pack(skill_dir, module='', max_chars=DEFAULT_MAX_CHARS, extra_refs=False):
    """Return (method_text, meta). Falls back to '' when the skill is unavailable."""
    if not skill_dir:
        return '', {'source': 'none', 'sections': [], 'chars': 0}
    skill_md = os.path.join(skill_dir, 'SKILL.md')
    try:
        mtime = os.path.getmtime(skill_md)
    except OSError:
        return '', {'source': 'none', 'sections': [], 'chars': 0}
    key = (skill_md, mtime, module or '', max_chars, bool(extra_refs))
    if key in _cache:
        return _cache[key]
    markdown = _read(skill_md)
    if not markdown:
        return '', {'source': 'none', 'sections': [], 'chars': 0}
    sections = _split_sections(markdown)
    picked, titles = [], []
    for want in DEFAULT_SECTIONS:
        for title, content in sections.items():
            if title.startswith(want) or want in title:
                picked.append(content)
                titles.append(title)
                break
    text = '\n\n'.join(picked).strip()
    if module:
        text = ('当前BUG模块：%s。优先按该模块的指纹/协议表排查。\n\n' % module) + text
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + '\n…（方法提示包已按 %d 字符截断）' % max_chars
    result = (text, {'source': skill_md, 'sections': titles, 'chars': len(text)})
    _cache[key] = result
    return result


def clear_cache():
    _cache.clear()
