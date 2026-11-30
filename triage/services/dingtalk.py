#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DingTalk (钉钉) OAuth2 login helper — optional, stdlib + httpx only.

Flow (corporate internal app, PC scan login):
  1. /api/auth/dingtalk/authorize -> redirect user to login.dingtalk.com/oauth2/auth
  2. DingTalk redirects back to /api/auth/dingtalk/callback?authCode=...&state=...
  3. exchange authCode -> userAccessToken -> /contact/users/me -> unionId + nick
  4. map to a local account (created on first login, role=tester)

If the environment variable TRIAGE_DINGTALK_MOCK=1 is set AND the authCode starts
with "mock:", the DingTalk API calls are skipped. This exists only for offline
tests — never enable it in production.
"""
import json
import os
import urllib.parse

import httpx

from triage.storage import repo

CFG_KEY = 'dingtalk_config'
AUTH_URL = 'https://login.dingtalk.com/oauth2/auth'
TOKEN_URL = 'https://api.dingtalk.com/v1.0/oauth2/userAccessToken'
ME_URL = 'https://api.dingtalk.com/v1.0/contact/users/me'

DEFAULT_CONFIG = {
    'enabled': False,
    'corp_id': '',
    'app_key': '',
    'app_secret': '',
    'agent_id': '',
    'redirect_uri': '',
}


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
    return {
        'configured': bool(cfg.get('app_key') and cfg.get('app_secret')),
        'enabled': bool(cfg.get('enabled')) and bool(cfg.get('app_key') and cfg.get('app_secret')),
        'corp_id': cfg.get('corp_id', ''),
        'app_key': cfg.get('app_key', ''),
        'agent_id': cfg.get('agent_id', ''),
        'redirect_uri': cfg.get('redirect_uri', ''),
        'has_secret': bool(cfg.get('app_secret')),
    }


def authorize_url(cfg, state, redirect_uri):
    q = urllib.parse.urlencode({
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'client_id': cfg['app_key'],
        'scope': 'openid',
        'state': state,
        'prompt': 'consent',
    })
    return AUTH_URL + '?' + q


def _mock_enabled():
    return os.environ.get('TRIAGE_DINGTALK_MOCK') == '1'


def exchange_code(cfg, code, timeout=20):
    """Return {'unionid':..., 'openid':..., 'nick':...} or raise RuntimeError."""
    code = code or ''
    if _mock_enabled() and code.startswith('mock:'):
        parts = code[5:].split(':', 2)
        unionid = parts[0] or 'mock-union'
        nick = parts[1] if len(parts) > 1 else 'mockuser'
        return {'unionid': 'mock-' + unionid, 'openid': 'mock-open-' + unionid, 'nick': nick}
    if not cfg.get('app_key') or not cfg.get('app_secret'):
        raise RuntimeError('钉钉应用未配置（app_key / app_secret）')
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(TOKEN_URL, json={
                'clientId': cfg['app_key'],
                'clientSecret': cfg['app_secret'],
                'code': code,
                'grantType': 'authorization_code',
            })
            if r.status_code != 200:
                raise RuntimeError('钉钉换取 token 失败：HTTP %s %s' % (r.status_code, r.text[:200]))
            token = (r.json() or {}).get('accessToken')
            if not token:
                raise RuntimeError('钉钉 token 响应异常：%s' % r.text[:200])
            r2 = client.get(ME_URL, headers={'x-acs-dingtalk-access-token': token})
            if r2.status_code != 200:
                raise RuntimeError('钉钉获取用户失败：HTTP %s %s' % (r2.status_code, r2.text[:200]))
            me = r2.json() or {}
    except httpx.HTTPError as e:
        raise RuntimeError('请求钉钉失败：%s' % e)
    unionid = me.get('unionId') or me.get('unionid')
    if not unionid:
        raise RuntimeError('钉钉用户信息缺少 unionId：%s' % json.dumps(me, ensure_ascii=False)[:200])
    return {'unionid': unionid, 'openid': me.get('openId') or me.get('openid'), 'nick': me.get('nick') or ''}
