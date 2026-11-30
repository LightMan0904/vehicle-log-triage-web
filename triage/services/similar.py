#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lightweight similar-case ranking (keyword overlap, no vectors).

Reuses the knowledge tokenizer (ASCII words + Chinese bigrams). Ranking is
intentionally simple and explainable: matched terms + project/module bonuses.
"""
from triage.services import knowledge


def _probe_text(probe):
    return ' '.join(str(probe.get(k) or '') for k in ('title', 'symptom', 'module'))


def rank(probe, cases, limit=5):
    probe_terms = knowledge.terms(_probe_text(probe))
    if not probe_terms:
        return []
    probe_id = probe.get('id')
    probe_project = (probe.get('project') or '').strip()
    probe_module = (probe.get('module') or '').strip()
    out = []
    for c in cases:
        if c.get('deleted_at') or (probe_id and c.get('id') == probe_id):
            continue
        hay = ' '.join(str(c.get(k) or '') for k in ('title', 'symptom', 'module', 'project')).lower()
        matched = [t for t in probe_terms if t in hay]
        module_match = bool(probe_module) and probe_module == (c.get('module') or '').strip()
        project_match = bool(probe_project) and probe_project == (c.get('project') or '').strip()
        # one common word (e.g. "失败") is not enough unless the module matches exactly
        if len(matched) < 2 and not module_match:
            continue
        score = len(matched)
        if project_match:
            score += 2
        if module_match:
            score += 3
        result = c.get('result') or {}
        boundary = result.get('boundary') or {}
        summary = boundary.get('conclusion') or c.get('symptom') or ''
        out.append({
            'id': c.get('id'), 'title': c.get('title') or '',
            'status': c.get('status'), 'grade': c.get('grade'),
            'project': c.get('project') or '', 'module': c.get('module') or '',
            'owner': c.get('owner'), 'updated_at': c.get('updated_at') or c.get('created_at'),
            'score': score,
            'matched': matched[:6],
            'similarity': min(99, int(round(score * 100.0 / max(6, len(probe_terms) + 5)))),
            'summary': summary[:120],
        })
    out.sort(key=lambda x: (-x['score'], x.get('updated_at') or ''))
    return out[:max(1, min(20, int(limit)))]
