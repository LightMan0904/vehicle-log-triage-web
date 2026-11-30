#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lightweight knowledge base: project docs + keyword retrieval for AI evidence.

No embedding model, no external service: ASCII words + Chinese bigrams scoring.
"""
import re

from triage.storage import repo

MAX_CONTENT = 200000
MAX_TITLE = 120

DOC_TYPES = [
    {'id': 'project_profile', 'label': '项目档案'},
    {'id': 'state_machine', 'label': '状态机/流程'},
    {'id': 'protocol', 'label': '协议/字段'},
    {'id': 'other', 'label': '其他'},
]
TYPE_LABELS = {x['id']: x['label'] for x in DOC_TYPES}


def _terms(text):
    text = text or ''
    words = re.findall(r'[A-Za-z0-9_\.\-]{2,}', text.lower())
    cjk = ''.join(ch for ch in text if '\u4e00' <= ch <= '\u9fff')
    bigrams = ['%s%s' % (cjk[i], cjk[i + 1]) for i in range(len(cjk) - 1)]
    return [t for t in set(words + bigrams) if len(t) >= 2]


def terms(text):
    """Public tokenizer shared with similar-case ranking."""
    return _terms(text)


def snippet(content, terms, width=180):
    content = content or ''
    low = content.lower()
    pos = -1
    for t in terms:
        p = low.find(t)
        if p >= 0 and (pos < 0 or p < pos):
            pos = p
    if pos < 0:
        pos = 0
    start = max(0, pos - width // 3)
    seg = content[start:start + width].replace('\r', ' ').replace('\n', ' ')
    return ('…' if start > 0 else '') + seg + ('…' if start + width < len(content) else '')


def brief(doc):
    content = doc.get('content') or ''
    return {
        'id': doc.get('id'), 'title': doc.get('title'), 'project': doc.get('project') or '',
        'doc_type': doc.get('doc_type') or 'other',
        'doc_type_label': TYPE_LABELS.get(doc.get('doc_type'), doc.get('doc_type') or '其他'),
        'size': len(content), 'created_by': doc.get('created_by'),
        'updated_at': doc.get('updated_at') or doc.get('created_at'),
    }


def search(project, query, limit=3):
    terms = _terms(query)
    docs = repo.list_docs(project or None)
    scored = []
    for d in docs:
        hay = ((d.get('title') or '') + '\n' + (d.get('content') or '')).lower()
        score = sum(hay.count(t) for t in terms)
        if score > 0:
            scored.append((score, d))
    scored.sort(key=lambda x: -x[0])
    out = []
    for score, d in scored[:limit]:
        item = brief(d)
        item['score'] = score
        item['snippet'] = snippet(d.get('content') or '', terms)
        out.append(item)
    return out


def retrieve(case, limit=3, max_chars=4000):
    """Return (evidence_text, used_docs) for the AI prompt."""
    project = (case.get('project') or '').strip()
    query = ' '.join(str(case.get(k) or '') for k in ('title', 'symptom', 'module'))
    hits = search(project, query, limit=limit)
    if not hits:
        return '', []
    lines, used, total = [], [], 0
    for i, h in enumerate(hits):
        scope = ('项目 %s' % h['project']) if h['project'] else '通用'
        text = '【文档%d】%s（%s · %s）\n%s' % (
            i + 1, h['title'], h['doc_type_label'], scope, h['snippet'][:900])
        if total + len(text) > max_chars:
            break
        lines.append(text)
        total += len(text)
        used.append({'id': h['id'], 'title': h['title']})
    return '\n\n'.join(lines), used
