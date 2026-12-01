#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Human-friendly event-time parsing + triage time window (stdlib only).

Accepted examples (returned canonical form is ``YYYY-MM-DD HH:MM:SS``):
    2026-11-24 18:47:21
    2026/11/24 18:47
    2026.11.24 18:47:21
    2026-11-24T18:47:21
    2026年11月24日 18点47分21秒
    2026年11月24日 18:47:21
    18:47:21 / 18点47分 (time only; date defaults to the case creation date)
"""
import re
from datetime import datetime

WINDOW_BEFORE_MIN = 2
WINDOW_AFTER_MIN = 6
WINDOW_BEFORE_MAX = 30
WINDOW_AFTER_MAX = 120
DEVICE_EXTRA_MIN = 10

_CN_MAP = str.maketrans({
    '年': '-', '月': '-', '日': ' ', '号': ' ', '时': ':', '点': ':',
    '分': ':', '秒': ' ', '：': ':', '／': '/', '．': '.',
    '\u3000': ' ', '\u00a0': ' ',
})

_DATE_TIME_RE = re.compile(
    r'^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\s+(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?$')
_TIME_ONLY_RE = re.compile(r'^(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?$')


def _normalize(text):
    s = (text or '').strip()
    # ISO "T" separator only between digits
    s = re.sub(r'(?<=\d)T(?=\d)', ' ', s)
    s = s.replace('上午', ' ').replace('下午', ' ').replace('AM', ' ').replace('PM', ' ')
    s = s.translate(_CN_MAP)
    s = re.sub(r'\s+', ' ', s).strip()
    s = s.rstrip(':').strip()
    return s


def parse_event_time(value):
    """Return ``(datetime, has_date)`` or ``None`` when the format is not understood."""
    raw = (value or '').strip()
    if not raw:
        return None
    am = bool(re.search(r'上午|AM', raw, re.I))
    pm = bool(re.search(r'下午|PM', raw, re.I))
    s = _normalize(raw)
    m = _DATE_TIME_RE.match(s)
    has_date = True
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hour, minute = int(m.group(4)), int(m.group(5))
        second = int(m.group(6) or 0)
    else:
        m = _TIME_ONLY_RE.match(s)
        if not m:
            return None
        has_date = False
        year, month, day = 2000, 1, 1
        hour, minute = int(m.group(1)), int(m.group(2))
        second = int(m.group(3) or 0)
    if pm and hour < 12:
        hour += 12
    if am and hour == 12:
        hour = 0
    try:
        return datetime(year, month, day, hour, minute, second), has_date
    except ValueError:
        return None


def canonical_event_time(value, default_date=None):
    """Return ``YYYY-MM-DD HH:MM:SS`` or ``None`` if unparseable."""
    parsed = parse_event_time(value)
    if not parsed:
        return None
    dt, has_date = parsed
    if not has_date:
        base = default_date
        if isinstance(base, str):
            base_parsed = parse_event_time(base)
            base = base_parsed[0] if base_parsed else None
        if not isinstance(base, datetime):
            base = datetime.now()
        dt = dt.replace(year=base.year, month=base.month, day=base.day)
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def window_seconds(value, time_type='pc', before_min=None, after_min=None):
    """Return ``(start_seconds, end_seconds, label)`` or ``None`` for a bad time.

    ``before_min``/``after_min`` override the default 2/6 minute window. They are
    validated by the API layer; this function clamps defensively so a direct
    caller cannot produce a negative or multi-day window.
    """
    parsed = parse_event_time(value)
    if not parsed:
        return None
    dt = parsed[0]
    base = dt.hour * 3600 + dt.minute * 60 + dt.second
    try:
        before_min = WINDOW_BEFORE_MIN if before_min is None else int(before_min)
        after_min = WINDOW_AFTER_MIN if after_min is None else int(after_min)
    except (TypeError, ValueError):
        before_min, after_min = WINDOW_BEFORE_MIN, WINDOW_AFTER_MIN
    before_min = max(1, min(WINDOW_BEFORE_MAX, before_min))
    after_min = max(1, min(WINDOW_AFTER_MAX, after_min))
    before = before_min * 60
    after = after_min * 60
    if time_type == 'device':
        before += DEVICE_EXTRA_MIN * 60
        after += DEVICE_EXTRA_MIN * 60
    start = max(0, base - before)
    end = min(24 * 3600 - 1, base + after)
    return start, end, '%02d:%02d:%02d - %02d:%02d:%02d' % (
        start // 3600, start % 3600 // 60, start % 60,
        end // 3600, end % 3600 // 60, end % 60)
