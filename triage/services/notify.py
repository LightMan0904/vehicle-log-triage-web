#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Optional DingTalk group-robot webhook notifications (stdlib + httpx only).

Config is stored in the SQLite meta table:
    {"enabled": bool, "webhook_url": str, "secret": str}

Robot URL from DingTalk group settings. If the robot uses signature (加签),
fill `secret` and we append `timestamp` + `sign` automatically.
"""
import base64
import hashlib
import hmac
import json
import threading
import time
import urllib.parse

import httpx

from triage.storage import repo

CFG_KEY = 'notify_config'
DEFAULT_CONFIG = {'enabled': False, 'webhook_url': '', 'secret': ''}


def get_config():
    cfg = dict(DEFAULT_CONFIG)
    saved = repo.get_meta(CFG_KEY, {}) or {}
    if isinstance(saved, dict):
        cfg.update({k: saved.get(k, v) for k, v in DEFAULT_CONFIG.items()})
    return cfg


def save_config(cfg):
    clean = {k: cfg.get(k, v) for k, v in DEFAULT_CONFIG.items()}
    clean['enabled'] = bool(clean.get('enabled'))
    repo.set_meta(CFG_KEY, clean)
    return clean


def public_config(cfg=None):
    cfg = cfg or get_config()
    url = cfg.get('webhook_url') or ''
    host = ''
    if url:
        try:
            host = urllib.parse.urlparse(url).netloc
        except Exception:
            host = ''
    return {
        'enabled': bool(cfg.get('enabled')) and bool(url),
        'has_url': bool(url),
        'url_masked': (host[:40] + '…') if host else '',
        'has_secret': bool(cfg.get('secret')),
    }


def signed_url(cfg):
    url = cfg.get('webhook_url') or ''
    secret = cfg.get('secret') or ''
    if not secret:
        return url
    ts = str(int(time.time() * 1000))
    string_to_sign = '%s\n%s' % (ts, secret)
    digest = hmac.new(secret.encode('utf-8'), string_to_sign.encode('utf-8'),
                      digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    joiner = '&' if '?' in url else '?'
    return '%s%stimestamp=%s&sign=%s' % (url, joiner, ts, sign)


def send(cfg, text, timeout=10):
    """Send one text message. Returns (ok, detail)."""
    if not cfg.get('enabled'):
        return False, '通知未启用'
    url = cfg.get('webhook_url') or ''
    if not url:
        return False, '未配置 Webhook 地址'
    payload = {'msgtype': 'text', 'text': {'content': text}}
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(signed_url(cfg), json=payload)
    except httpx.HTTPError as e:
        return False, '请求失败：%s' % e
    detail = r.text[:300]
    try:
        data = r.json()
        if data.get('errcode') not in (0, None):
            return False, '钉钉返回 errcode=%s %s' % (data.get('errcode'), data.get('errmsg'))
        return True, detail
    except Exception:
        return (r.status_code == 200), detail


def send_async(text):
    """Fire-and-forget: never blocks the request path, never raises."""
    cfg = get_config()
    if not cfg.get('enabled') or not cfg.get('webhook_url'):
        return False

    def _run():
        try:
            send(cfg, text)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()
    return True
