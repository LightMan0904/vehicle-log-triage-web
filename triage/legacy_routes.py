#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local web app for the vehicle-log-triage skill: multi-provider AI, per-user settings, case library.

v0.2 adds: case edit/soft-delete/restore, status workflow, assignee, comments/events,
attachment management, pagination/sorting, analysis history & retry, stale-job recovery.
"""
import csv
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from triage import config, timeutil
from triage.services import ai, backup, dingtalk, knowledge, notify, pipeline, similar
from triage.storage import repo

BASE = config.ROOT
STATIC = config.STATIC_DIR
DATA = config.DATA_DIR
CASES_DIR = config.CASES_DIR
USERS_PATH = config.USERS_PATH
os.makedirs(CASES_DIR, exist_ok=True)

DEFAULT_SETTINGS = {
    'provider': 'deepseek',
    'model': 'deepseek-chat',
    'api_key': '',
    'base_url': '',
    'skill_dir': os.environ.get('TRIAGE_SKILL_DIR', ''),
    'python_exe': sys.executable,
    'mock': False,
}

STATUS_LABELS = {
    'created': '新建', 'preprocessed': '已预处理', 'analyzing': '分析中',
    'done': '已分析', 'dev_confirm': '待开发确认', 'fixed': '已修复',
    'verified': '已验证', 'closed': '已关闭', 'suspended': '挂起',
    'cancelled': '已取消', 'error': '出错',
}

ROLE_LABELS = {'admin': '管理员', 'tester': '测试', 'developer': '开发', 'viewer': '只读'}
ROLES = list(ROLE_LABELS)

# current -> allowed next states. SYSTEM states are set by the server; MANUAL are user-driven.
TRANSITIONS = {
    'created': ['preprocessed', 'cancelled'],
    'preprocessed': ['analyzing', 'cancelled'],
    'analyzing': ['done', 'error', 'cancelled'],
    'done': ['dev_confirm', 'fixed', 'verified', 'closed', 'suspended'],
    'dev_confirm': ['fixed', 'suspended', 'closed'],
    'fixed': ['verified', 'dev_confirm', 'closed'],
    'verified': ['closed', 'dev_confirm'],
    'closed': ['done'],
    'suspended': ['done', 'closed'],
    'cancelled': ['preprocessed', 'done'],
    'error': ['preprocessed', 'analyzing', 'cancelled'],
}
MANUAL_TARGETS = {'done', 'dev_confirm', 'fixed', 'verified', 'closed', 'suspended'}
SORTABLE = {'created_at', 'updated_at', 'event_time', 'grade', 'status', 'title'}
MAX_UPLOAD_MB = int(os.environ.get('TRIAGE_MAX_UPLOAD_MB', '1024'))
MAX_FILES = int(os.environ.get('TRIAGE_MAX_FILES', '50'))
MAX_COMMENT_LEN = 2000
EVENT_CAP = 300

SESSION_DAYS = 7
_case_locks = defaultdict(threading.Lock)
# Limit concurrent heavy AI analyses per instance (each analysis may call the
# model 4-8 times: retrieval plans + markdown + JSON). Queued analyses wait for
# a slot; the watchdog still guards them.
ANALYZE_CONCURRENCY = max(1, int(os.environ.get('TRIAGE_ANALYZE_CONCURRENCY', '2')))
_analyze_sem = threading.BoundedSemaphore(ANALYZE_CONCURRENCY)
_oauth_states = {}  # dingtalk oauth state -> created timestamp
OAUTH_STATE_TTL = 600

app = FastAPI(title='车载日志问题定位控制台')
app.mount('/static', StaticFiles(directory=STATIC), name='static')


# ---------------- basic helpers ----------------
def now_str():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def load_json(path, default):
    try:
        return json.load(open(path, encoding='utf-8'))
    except Exception:
        return default


def save_json(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_users():
    return repo.load_users()


def save_users(users):
    repo.save_users(users)


def hash_pw(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 120000).hex()


def user_role(user):
    role = (user or {}).get('role')
    if role in ROLE_LABELS:
        return role
    return 'admin' if (user or {}).get('is_admin') else 'tester'


def public_user(username, user):
    s = dict(DEFAULT_SETTINGS)
    s.update(user.get('settings') or {})
    role = user_role(user)
    return {
        'username': username,
        'role': role,
        'role_label': ROLE_LABELS[role],
        'is_admin': role == 'admin',
        'disabled': bool(user.get('disabled')),
        'auth_source': user.get('auth_source') or 'local',
        'dingtalk_nick': user.get('dingtalk_nick') or '',
        'provider': s['provider'],
        'model': s['model'],
        'base_url': s['base_url'],
        'skill_dir': s['skill_dir'],
        'mock': bool(s['mock']),
        'has_key': bool(s['api_key']),
        'api_key_masked': ('%s****%s' % (s['api_key'][:6], s['api_key'][-4:])) if s.get('api_key') else '',
    }


def is_admin(username):
    return user_role(load_users().get(username) or {}) == 'admin'


def can_view_case(case, username):
    if is_admin(username):
        return True
    if case.get('owner') == username or case.get('assignee') == username:
        return True
    proj = (case.get('project') or '').strip()
    return bool(proj) and proj in repo.projects_of(username)


def can_edit_case(case, username):
    return is_admin(username) or case.get('owner') == username


def require_view(case, username):
    if not can_view_case(case, username):
        raise HTTPException(403, '无权访问该BUG')


def require_edit(case, username):
    if not can_edit_case(case, username):
        raise HTTPException(403, '只有BUG负责人或管理员可以操作该BUG')


def audit(request, actor, action, target_type=None, target_id=None, detail=None):
    try:
        repo.add_audit(actor=actor, action=action, target_type=target_type, target_id=target_id,
                       detail=(json.dumps(detail, ensure_ascii=False)[:1000] if detail else None),
                       ip=(request.client.host if request.client else None))
    except Exception:
        pass


NOTIFY_EVENTS = [
    {'id': 'assign', 'label': '被指派'},
    {'id': 'analysis', 'label': '分析完成'},
    {'id': 'analysis_error', 'label': '分析失败/超时'},
    {'id': 'status', 'label': '状态变更'},
    {'id': 'comment', 'label': '新评论'},
]
NOTIFY_DEFAULT_RULES = {
    'inapp': {e['id']: True for e in NOTIFY_EVENTS},
    'webhook': {'assign': True, 'analysis': True, 'analysis_error': True, 'status': False, 'comment': False},
}


def notify_rules():
    cfg = repo.get_meta('notify_rules', {}) or {}
    rules = {'inapp': dict(NOTIFY_DEFAULT_RULES['inapp']),
             'webhook': dict(NOTIFY_DEFAULT_RULES['webhook'])}
    if isinstance(cfg, dict):
        for channel in ('inapp', 'webhook'):
            src = cfg.get(channel)
            if isinstance(src, dict):
                for e in rules[channel]:
                    if e in src:
                        rules[channel][e] = bool(src[e])
    return rules


def push_user_notification(username, type_, title, body='', case_id=None):
    """In-app notification + optional DingTalk webhook, honoring admin rules (never raises)."""
    if not username:
        return
    try:
        rules = notify_rules()
    except Exception:
        rules = {'inapp': {type_: True}, 'webhook': {type_: False}}
    if rules['inapp'].get(type_, True):
        try:
            if not repo.notification_recent_exists(username, type_, case_id):
                repo.add_notification(username, type_, title, body, case_id)
        except Exception:
            pass
    if rules['webhook'].get(type_, False):
        try:
            notify.send_async('[车载日志问题定位] %s%s' % (title, ('\n' + body) if body else ''))
        except Exception:
            pass


def notify_case_status(case, actor, old_status, new_status):
    for u in case_recipients(case):
        if u == actor:
            continue
        push_user_notification(u, 'status', 'BUG状态变更：%s' % (case.get('title') or case.get('id')),
                               '%s → %s（%s）' % (STATUS_LABELS.get(old_status, old_status),
                                                 STATUS_LABELS.get(new_status, new_status), actor),
                               case.get('id'))


def notify_case_comment(case, actor, content):
    for u in case_recipients(case):
        if u == actor:
            continue
        push_user_notification(u, 'comment', 'BUG有新评论：%s' % (case.get('title') or case.get('id')),
                               '%s：%s' % (actor, content[:80]), case.get('id'))


def case_recipients(case):
    return [u for u in {case.get('owner'), case.get('assignee')} if u]


def set_session(response, username):
    token = secrets.token_urlsafe(24)
    repo.put_session(token, username, time.time() + SESSION_DAYS * 86400)
    response.set_cookie('sid', token, max_age=SESSION_DAYS * 86400, httponly=True, samesite='lax')
    return response


def current_user(request: Request):
    token = request.cookies.get('sid')
    return repo.get_session(token) if token else None


def require_user(request: Request):
    u = current_user(request)
    if not u:
        raise HTTPException(401, '未登录')
    return u


def user_settings(username):
    users = load_users()
    s = dict(DEFAULT_SETTINGS)
    s.update((users.get(username) or {}).get('settings') or {})
    return s


def kind_of(name):
    ext = os.path.splitext(name)[1].lower()
    if ext == '.rtf':
        return 'rtf'
    if ext in ('.log', '.txt'):
        return 'log'
    if ext in ('.pcap', '.pcapng', '.cap'):
        return 'pcap'
    return 'other'


# ---------------- case storage ----------------
def case_dir(cid):
    return os.path.join(CASES_DIR, cid)


def _normalize_case(c):
    ver = c.get('version')
    if not isinstance(ver, int):
        if ver and not c.get('version_text'):
            c['version_text'] = str(ver)
        c['version'] = 1
    c.setdefault('updated_at', c.get('created_at') or now_str())
    c.setdefault('deleted_at', None)
    c.setdefault('deleted_by', None)
    c.setdefault('assignee', c.get('owner'))
    c.setdefault('status_history', [])
    c.setdefault('events', [])
    c.setdefault('comments', [])
    c.setdefault('analysis_ids', [])
    c.setdefault('active_analysis', None)
    c.setdefault('version_text', '')
    c.setdefault('logs', [])
    c.setdefault('chat', [])
    c.setdefault('located', False)
    c.setdefault('located_at', None)
    c.setdefault('located_by', None)
    c.setdefault('report', None)
    c.setdefault('analysis_profile', pipeline.profile_for_case(c))
    if c.get('status') not in STATUS_LABELS:
        c['status'] = 'created'
    raw_time = c.get('event_time') or ''
    canon = timeutil.canonical_event_time(raw_time)
    if canon and canon != raw_time:
        c.setdefault('event_time_raw', raw_time)
        c['event_time'] = canon
    return c


def load_case(cid):
    c = repo.get_case(cid)
    if not c:
        p = os.path.join(case_dir(cid), 'case.json')
        if not os.path.exists(p):
            raise HTTPException(404, 'BUG不存在')
        c = load_json(p, {})
    return _normalize_case(c)


def save_case(case):
    repo.put_case(case)


def mutate_case(cid, fn):
    """Read-modify-write one case under a per-case lock, bumping version."""
    with _case_locks[cid]:
        case = load_case(cid)
        fn(case)
        case['version'] = int(case.get('version') or 0) + 1
        case['updated_at'] = now_str()
        save_case(case)
        return case


def add_event(case, actor, type_, **payload):
    ev = {'id': secrets.token_hex(6), 'type': type_, 'actor': actor or 'system', 'at': now_str()}
    ev.update({k: v for k, v in payload.items() if v is not None})
    case.setdefault('events', []).append(ev)
    if len(case['events']) > EVENT_CAP:
        case['events'] = case['events'][-EVENT_CAP:]
    return ev


# ---------------- analysis records ----------------
def load_analysis(cid, aid):
    rec = repo.get_analysis(aid)
    if not rec or rec.get('case_id') != cid:
        raise HTTPException(404, '分析记录不存在')
    return rec


def save_analysis(cid, rec):
    rec['case_id'] = cid
    repo.put_analysis(rec)


def update_analysis(cid, aid, **fields):
    rec = repo.get_analysis(aid)
    if not rec:
        return
    rec.update(fields)
    repo.put_analysis(rec)


def list_analyses(cid):
    out = []
    for rec in repo.list_analyses(cid):
        out.append({
            'id': rec.get('id'), 'mode': rec.get('mode'), 'profile': rec.get('profile'),
            'profile_label': pipeline.profile_label(rec.get('profile')) if rec.get('profile') else '',
            'provider': rec.get('provider'), 'model': rec.get('model'), 'status': rec.get('status'),
            'created_by': rec.get('created_by'),
            'started_at': rec.get('started_at'), 'finished_at': rec.get('finished_at'),
            'duration_ms': rec.get('duration_ms'), 'usage': rec.get('usage'),
            'error': rec.get('error'),
            'knowledge_docs': rec.get('knowledge_docs') or [],
            'summary': ((rec.get('result') or {}).get('boundary') or {}).get('conclusion')
            or (rec.get('result') or {}).get('summary'),
        })
    out.sort(key=lambda x: x.get('started_at') or '', reverse=True)
    return out


def finish_running_analyses(cid, status, error=None):
    for brief in list_analyses(cid):
        if brief.get('status') == 'running':
            update_analysis(cid, brief['id'], status=status, finished_at=now_str(),
                            error=error or brief.get('error'))


def cancel_running(cid, actor):
    """Cancel an in-flight analysis (case + analysis records) if any."""
    case = load_case(cid)
    aid = case.get('active_analysis')
    if not aid and case.get('status') != 'analyzing':
        return False

    def fn(c):
        c['active_analysis'] = None
        if c.get('status') == 'analyzing':
            c['status'] = 'cancelled'
            c.setdefault('status_history', []).append(
                {'from': 'analyzing', 'to': 'cancelled', 'by': actor, 'at': now_str(), 'reason': '取消分析'})
        add_event(c, actor, 'analyze_cancel', analysis_id=aid)
    mutate_case(cid, fn)
    if aid:
        update_analysis(cid, aid, status='cancelled', finished_at=now_str(), error='用户取消')
    else:
        finish_running_analyses(cid, 'cancelled', '用户取消')
    return True


# ---------------- auth ----------------
@app.post('/api/auth/register')
async def register(req: Request):
    body = await req.json()
    username = (body.get('username') or '').strip()
    password = body.get('password') or ''
    if not re.fullmatch(r'[a-zA-Z0-9_\u4e00-\u9fa5]{2,20}', username):
        raise HTTPException(400, '用户名需 2~20 位（字母/数字/下划线/中文）')
    if len(password) < 6:
        raise HTTPException(400, '密码至少 6 位')
    users = load_users()
    if username in users:
        raise HTTPException(400, '用户名已存在')
    salt = secrets.token_hex(8)
    first = len(users) == 0
    role = 'admin' if first else 'tester'
    users[username] = {
        'salt': salt,
        'password': hash_pw(password, salt),
        'role': role,
        'is_admin': first,
        'disabled': False,
        'created_at': now_str(),
        'settings': dict(DEFAULT_SETTINGS),
    }
    save_users(users)
    audit(req, username, 'register', 'user', username, {'role': role})
    resp = JSONResponse({'ok': True, 'username': username, 'role': role,
                         'role_label': ROLE_LABELS[role], 'is_admin': first})
    return set_session(resp, username)


@app.post('/api/auth/login')
async def login(req: Request):
    body = await req.json()
    username = (body.get('username') or '').strip()
    password = body.get('password') or ''
    users = load_users()
    u = users.get(username)
    if not u or hash_pw(password, u.get('salt', '00')) != u.get('password'):
        audit(req, username or '-', 'login_failed')
        raise HTTPException(401, '用户名或密码错误')
    if u.get('disabled'):
        audit(req, username, 'login_blocked')
        raise HTTPException(403, '账号已被禁用，请联系管理员')
    role = user_role(u)
    audit(req, username, 'login')
    resp = JSONResponse({'ok': True, 'username': username, 'role': role,
                         'role_label': ROLE_LABELS[role], 'is_admin': role == 'admin'})
    return set_session(resp, username)


@app.post('/api/auth/logout')
async def logout(req: Request):
    token = req.cookies.get('sid')
    username = current_user(req)
    if token:
        repo.delete_session(token)
    if username:
        audit(req, username, 'logout')
    resp = JSONResponse({'ok': True})
    resp.delete_cookie('sid')
    return resp


# ---------------- dingtalk login (optional) ----------------
def _find_or_create_dingtalk_user(info):
    unionid = info['unionid']
    nick = (info.get('nick') or '').strip()
    users = load_users()
    for name, u in users.items():
        if u.get('dingtalk_unionid') == unionid:
            return name
    base = re.sub(r'[^a-zA-Z0-9_\u4e00-\u9fa5]', '', nick)[:12] or 'dd'
    name = base
    i = 2
    while name in users:
        name = '%s%d' % (base, i)
        i += 1
    first = len(users) == 0
    salt = secrets.token_hex(8)
    users[name] = {
        'salt': salt,
        'password': hash_pw(secrets.token_urlsafe(24), salt),
        'role': 'admin' if first else 'tester',
        'is_admin': first,
        'disabled': False,
        'auth_source': 'dingtalk',
        'dingtalk_unionid': unionid,
        'dingtalk_nick': nick,
        'created_at': now_str(),
        'settings': dict(DEFAULT_SETTINGS),
    }
    save_users(users)
    return name


@app.get('/api/auth/dingtalk/status')
def dingtalk_status():
    pub = dingtalk.public_config()
    return {'configured': pub['configured'], 'enabled': pub['enabled']}


@app.get('/api/auth/dingtalk/authorize')
def dingtalk_authorize(request: Request):
    cfg = dingtalk.get_config()
    pub = dingtalk.public_config(cfg)
    if not pub['enabled']:
        raise HTTPException(400, '钉钉登录未启用或未配置，请用账号密码登录')
    now = time.time()
    for k in [k for k, v in _oauth_states.items() if now - v > OAUTH_STATE_TTL]:
        _oauth_states.pop(k, None)
    state = secrets.token_urlsafe(16)
    _oauth_states[state] = now
    redirect_uri = cfg.get('redirect_uri') or (str(request.base_url).rstrip('/') + '/api/auth/dingtalk/callback')
    return {'url': dingtalk.authorize_url(cfg, state, redirect_uri), 'state': state}


@app.get('/api/auth/dingtalk/callback')
def dingtalk_callback(request: Request, code: str = '', authCode: str = '', state: str = ''):
    t = _oauth_states.pop(state, None)
    if not t or time.time() - t > OAUTH_STATE_TTL:
        raise HTTPException(400, '钉钉登录状态已失效，请重新发起登录')
    code = code or authCode
    try:
        info = dingtalk.exchange_code(dingtalk.get_config(), code)
    except Exception as e:
        return JSONResponse({'ok': False, 'error': str(e)}, status_code=502)
    username = _find_or_create_dingtalk_user(info)
    audit(request, username, 'login_dingtalk', 'user', username,
          {'nick': (info.get('nick') or '')[:20]})
    resp = RedirectResponse('/#/', status_code=302)
    return set_session(resp, username)


# ---------------- profile & provider ----------------
@app.get('/api/me')
def me(request: Request):
    username = require_user(request)
    users = load_users()
    return public_user(username, users.get(username, {}))


@app.get('/api/me/usage')
def my_usage(request: Request, days: int = 7):
    username = require_user(request)
    days = max(1, min(90, int(days or 7)))
    start = datetime.now() - timedelta(days=days - 1)
    since = start.strftime('%Y-%m-%d 00:00:00')
    by_day = {}
    for rec in repo.analyses_since(since):
        if rec.get('created_by') != username:
            continue
        usage = rec.get('usage') or {}
        day = str(rec.get('started_at') or '')[:10]
        if not day:
            continue
        row = by_day.setdefault(day, {'date': day, 'prompt_tokens': 0, 'completion_tokens': 0,
                                      'calls': 0, 'analyses': 0})
        row['prompt_tokens'] += int(usage.get('prompt_tokens') or 0)
        row['completion_tokens'] += int(usage.get('completion_tokens') or 0)
        row['calls'] += int(usage.get('calls') or 0)
        row['analyses'] += 1
    days_list = []
    for i in range(days):
        day = (start + timedelta(days=i)).strftime('%Y-%m-%d')
        days_list.append(by_day.get(day) or {'date': day, 'prompt_tokens': 0,
                                             'completion_tokens': 0, 'calls': 0, 'analyses': 0})
    totals = {k: sum(d[k] for d in days_list) for k in ('prompt_tokens', 'completion_tokens', 'calls', 'analyses')}
    today = days_list[-1]
    return {'days': days_list, 'totals': totals, 'today': today, 'provider': 'local'}


@app.post('/api/me/settings')
async def save_settings(request: Request):
    username = require_user(request)
    body = await request.json()
    users = load_users()
    s = dict(DEFAULT_SETTINGS)
    s.update((users[username].get('settings') or {}))
    for k in ('provider', 'model', 'base_url', 'skill_dir'):
        if k in body and body[k] is not None:
            s[k] = str(body[k]).strip()
    if 'api_key' in body and body['api_key']:
        s['api_key'] = str(body['api_key']).strip()
    if body.get('clear_key'):
        s['api_key'] = ''
    if 'mock' in body:
        s['mock'] = bool(body['mock'])
    users[username]['settings'] = s
    save_users(users)
    audit(request, username, 'settings_update', 'user', username,
          {k: v for k, v in body.items() if k in ('provider', 'model', 'base_url', 'mock')})
    return {'ok': True}


@app.get('/api/providers')
def providers():
    return [{
        'id': pid, 'label': p['label'], 'base_url': p['base_url'], 'kind': p['kind'],
        'models': p['models'], 'note': p['note'], 'key_hint': p['key_hint'], 'docs': p['docs'],
    } for pid, p in ai.PROVIDERS.items()]


@app.post('/api/me/models')
async def models(request: Request):
    username = require_user(request)
    body = await request.json()
    s = user_settings(username)
    if body.get('provider'):
        s['provider'] = body['provider']
    if body.get('base_url'):
        s['base_url'] = body['base_url']
    if body.get('api_key'):
        s['api_key'] = body['api_key']
    real = ai.list_models(s)
    meta = ai.provider_meta(s.get('provider') or 'deepseek')
    return {'models': real or meta['models'], 'source': 'api' if real else 'static'}


@app.post('/api/me/test')
async def test_model(request: Request):
    username = require_user(request)
    body = await request.json()
    s = user_settings(username)
    for k in ('provider', 'model', 'base_url'):
        if body.get(k):
            s[k] = body[k]
    if body.get('api_key'):
        s['api_key'] = body['api_key']
    try:
        content, usage = ai.chat(s, [
            {'role': 'system', 'content': '你是测试助手。'},
            {'role': 'user', 'content': '只输出 JSON：{"ok": true, "msg": "pong"}'},
        ], max_tokens=60, json_mode=True, timeout=60)
        return {'ok': True, 'reply': content[:300], 'usage': usage}
    except Exception as e:
        return {'ok': False, 'error': str(e)}


@app.get('/api/users')
def users_list(request: Request):
    require_user(request)
    users = load_users()
    return [{'username': u, 'role': user_role(v), 'role_label': ROLE_LABELS[user_role(v)],
             'disabled': bool(v.get('disabled'))} for u, v in sorted(users.items())
            if not v.get('disabled')]


# ---------------- notifications (per user) ----------------
@app.get('/api/notifications')
def notifications(request: Request, unread: int = 0, limit: int = 50, type: str = ''):
    username = require_user(request)
    return {'items': repo.list_notifications(username, unread_only=bool(unread), limit=limit,
                                             type_=type or None),
            'unread': repo.unread_count(username),
            'types': NOTIFY_EVENTS}


@app.post('/api/notifications/read')
async def notifications_read(request: Request):
    username = require_user(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    ids = body.get('ids') if isinstance(body, dict) else None
    repo.mark_notifications_read(username, ids)
    return {'ok': True, 'unread': repo.unread_count(username)}


# ---------------- knowledge base ----------------
@app.get('/api/knowledge')
def knowledge_list(request: Request, project: str = ''):
    require_user(request)
    docs = repo.list_docs(project or None)
    return {'items': [knowledge.brief(d) for d in docs], 'doc_types': knowledge.DOC_TYPES}


@app.get('/api/knowledge/{kid}')
def knowledge_get(kid: int, request: Request):
    require_user(request)
    doc = repo.get_doc(kid)
    if not doc:
        raise HTTPException(404, '文档不存在')
    return doc


@app.post('/api/knowledge')
async def knowledge_create(request: Request):
    actor = require_user(request)
    if not is_admin(actor):
        raise HTTPException(403, '需要管理员权限')
    body = await request.json()
    title = (body.get('title') or '').strip()
    content = body.get('content') or ''
    if not title:
        raise HTTPException(400, '标题不能为空')
    if not content.strip():
        raise HTTPException(400, '内容不能为空')
    if len(content) > knowledge.MAX_CONTENT:
        raise HTTPException(400, '内容超过 %d 字符' % knowledge.MAX_CONTENT)
    doc_type = body.get('doc_type') if body.get('doc_type') in knowledge.TYPE_LABELS else 'other'
    project = (body.get('project') or '').strip()
    kid = repo.add_doc(project, title[:knowledge.MAX_TITLE], doc_type, content, actor)
    audit(request, actor, 'knowledge_create', 'knowledge', str(kid),
          {'title': title[:60], 'project': project, 'size': len(content)})
    return {'ok': True, 'id': kid}


@app.patch('/api/knowledge/{kid}')
async def knowledge_update(kid: int, request: Request):
    actor = require_user(request)
    if not is_admin(actor):
        raise HTTPException(403, '需要管理员权限')
    if not repo.get_doc(kid):
        raise HTTPException(404, '文档不存在')
    body = await request.json()
    fields = {}
    for k in ('project', 'title', 'doc_type', 'content'):
        if k in body and body[k] is not None:
            fields[k] = str(body[k])
    if 'content' in fields and len(fields['content']) > knowledge.MAX_CONTENT:
        raise HTTPException(400, '内容超过 %d 字符' % knowledge.MAX_CONTENT)
    if 'title' in fields:
        fields['title'] = fields['title'][:knowledge.MAX_TITLE]
    if 'doc_type' in fields and fields['doc_type'] not in knowledge.TYPE_LABELS:
        fields['doc_type'] = 'other'
    repo.update_doc(kid, **fields)
    audit(request, actor, 'knowledge_update', 'knowledge', str(kid), {'fields': list(fields)})
    return {'ok': True}


@app.delete('/api/knowledge/{kid}')
def knowledge_delete(kid: int, request: Request):
    actor = require_user(request)
    if not is_admin(actor):
        raise HTTPException(403, '需要管理员权限')
    if not repo.get_doc(kid):
        raise HTTPException(404, '文档不存在')
    repo.delete_doc(kid)
    audit(request, actor, 'knowledge_delete', 'knowledge', str(kid))
    return {'ok': True}


@app.post('/api/knowledge/search')
async def knowledge_search(request: Request):
    require_user(request)
    body = await request.json()
    return {'items': knowledge.search(body.get('project') or '', body.get('q') or '',
                                      int(body.get('limit') or 5))}


# ---------------- stats dashboard ----------------
def _ts(s):
    try:
        return datetime.strptime(s or '', '%Y-%m-%d %H:%M:%S')
    except Exception:
        return None


@app.get('/api/stats')
def get_stats(request: Request, days: int = 30):
    username = require_user(request)
    days = max(0, min(3650, int(days)))
    since = time.time() - days * 86400 if days else None
    cases = query_cases(username)
    selected = []
    for c in cases:
        dt = _ts(c.get('created_at'))
        if since and (not dt or dt.timestamp() < since):
            continue
        selected.append(c)

    analyses = []
    for c in selected:
        for a in repo.list_analyses(c['id']):
            dt = _ts(a.get('started_at'))
            if since and (not dt or dt.timestamp() < since):
                continue
            analyses.append((c, a))

    def count_by(key):
        m = {}
        for c in selected:
            v = c.get(key) or '未填写'
            m[v] = m.get(v, 0) + 1
        return sorted(m.items(), key=lambda kv: -kv[1])

    done = [a for _, a in analyses if a.get('status') == 'done']
    errors = [a for _, a in analyses if a.get('status') == 'error']
    durations = [a.get('duration_ms') for a in done if a.get('duration_ms')]
    tokens_in = sum((a.get('usage') or {}).get('prompt_tokens', 0) for a in done)
    tokens_out = sum((a.get('usage') or {}).get('completion_tokens', 0) for a in done)
    with_kb = sum(1 for a in done if a.get('knowledge_docs'))

    first_done = {}
    for c, a in analyses:
        if a.get('status') != 'done':
            continue
        dt = _ts(a.get('finished_at') or a.get('started_at'))
        if not dt:
            continue
        if c['id'] not in first_done or dt < first_done[c['id']]:
            first_done[c['id']] = dt
    locs = []
    for c in selected:
        if c['id'] in first_done:
            cd = _ts(c.get('created_at'))
            if cd:
                mins = (first_done[c['id']] - cd).total_seconds() / 60
                if mins >= 0:
                    locs.append(mins)

    span = days or 14
    daily = []
    for i in range(span - 1, -1, -1):
        d = datetime.fromtimestamp(time.time() - i * 86400).strftime('%Y-%m-%d')
        daily.append({'date': d[5:], 'cases': 0, 'analyses': 0})
    idx = {x['date']: x for x in daily}
    for c in selected:
        dt = _ts(c.get('created_at'))
        if dt:
            k = dt.strftime('%m-%d')
            if k in idx:
                idx[k]['cases'] += 1
    for _, a in analyses:
        dt = _ts(a.get('started_at'))
        if dt:
            k = dt.strftime('%m-%d')
            if k in idx:
                idx[k]['analyses'] += 1

    total = len(done) + len(errors)
    return {
        'days': days,
        'cases_total': len(selected),
        'analyses_total': len(analyses),
        'analyses_done': len(done),
        'analyses_error': len(errors),
        'ai_success_rate': round(len(done) * 100.0 / total, 1) if total else 0,
        'avg_duration_sec': round(sum(durations) / len(durations) / 1000, 1) if durations else 0,
        'avg_localize_min': round(sum(locs) / len(locs), 1) if locs else 0,
        'tokens_in': tokens_in,
        'tokens_out': tokens_out,
        'knowledge_docs': repo.counts().get('knowledge', 0),
        'analyses_with_knowledge': with_kb,
        'unread': repo.unread_count(username),
        'cases_by_status': [{'key': k, 'label': STATUS_LABELS.get(k, k), 'count': v} for k, v in count_by('status')],
        'cases_by_grade': [{'key': k, 'count': v} for k, v in count_by('grade')],
        'cases_by_project': [{'key': k, 'count': v} for k, v in count_by('project')][:10],
        'cases_by_module': [{'key': k, 'count': v} for k, v in count_by('module')][:10],
        'daily': daily,
    }


# ---------------- project workbench ----------------
@app.get('/api/projects')
def project_list(request: Request):
    username = require_user(request)
    counts = {}
    for c in query_cases(username):
        name = (c.get('project') or '').strip()
        if name:
            counts[name] = counts.get(name, 0) + 1
    return {'items': [{'name': k, 'case_count': v}
                      for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]}


@app.get('/api/projects/{name}/overview')
def project_overview(name: str, request: Request):
    username = require_user(request)
    name = (name or '').strip()
    if not name:
        raise HTTPException(400, '项目名不能为空')
    cases = [c for c in query_cases(username) if (c.get('project') or '').strip() == name]
    if not cases and not is_admin(username):
        raise HTTPException(404, '项目不存在或无权访问')

    def counts_of(key):
        m = {}
        for c in cases:
            v = c.get(key) or '未填写'
            m[v] = m.get(v, 0) + 1
        return sorted(m.items(), key=lambda kv: -kv[1])

    open_cases = [c for c in cases if c.get('status') != 'closed']
    analyses_total = sum(len(repo.list_analyses(c['id'])) for c in cases)
    all_docs = repo.list_docs(name)
    docs = [knowledge.brief(d) for d in all_docs if (d.get('project') or '').strip() == name]
    universal = [knowledge.brief(d) for d in all_docs if not (d.get('project') or '').strip()]
    members = set(repo.project_members(name))
    for c in cases:
        for u in (c.get('owner'), c.get('assignee')):
            if u:
                members.add(u)
    recent = sorted(cases, key=lambda c: str(c.get('updated_at') or ''), reverse=True)[:10]
    return {
        'name': name,
        'case_count': len(cases),
        'open_count': len(open_cases),
        'analyses_total': analyses_total,
        'tokens_in': sum((c.get('usage') or {}).get('prompt_tokens', 0) for c in cases),
        'tokens_out': sum((c.get('usage') or {}).get('completion_tokens', 0) for c in cases),
        'knowledge_docs': len(docs),
        'universal_docs': len(universal),
        'members': sorted(members),
        'cases_by_status': [{'key': k, 'label': STATUS_LABELS.get(k, k), 'count': v} for k, v in counts_of('status')],
        'cases_by_grade': [{'key': k, 'count': v} for k, v in counts_of('grade')],
        'cases_by_module': [{'key': k, 'count': v} for k, v in counts_of('module')],
        'recent_cases': [case_brief(c) for c in recent],
        'documents': docs,
        'universal_documents': universal,
    }


# ---------------- global search ----------------
def _search_snippet(text, q, width=160):
    text = text or ''
    low = text.lower()
    pos = low.find(q.lower())
    if pos < 0:
        pos = 0
    start = max(0, pos - width // 3)
    seg = text[start:start + width].replace('\r', ' ').replace('\n', ' ')
    return ('…' if start > 0 else '') + seg + ('…' if start + width < len(text) else '')


@app.get('/api/search')
def global_search(request: Request, q: str = '', limit: int = 10):
    username = require_user(request)
    q = (q or '').strip()
    if not q:
        raise HTTPException(400, '请输入搜索关键词')
    ql = q.lower()
    lim = max(1, min(50, int(limit)))
    cases, files = [], []
    for c in query_cases(username):
        hay = ' '.join(str(c.get(k) or '') for k in
                       ('title', 'symptom', 'project', 'module', 'id', 'owner', 'assignee')).lower()
        if ql in hay:
            cases.append(case_brief(c))
        for f in c.get('files') or []:
            if ql in (f.get('name') or '').lower():
                files.append({'case_id': c['id'], 'case_title': c.get('title') or '',
                              'name': f.get('name'), 'size': f.get('size'),
                              'kind': f.get('kind'), 'uploaded_at': f.get('uploaded_at')})
    docs = []
    for d in repo.list_docs():
        hay = ((d.get('title') or '') + '\n' + (d.get('content') or '')).lower()
        if ql in hay:
            item = knowledge.brief(d)
            item['snippet'] = _search_snippet(d.get('content') or '', q)
            docs.append(item)
    return {'q': q, 'cases': cases[:lim], 'documents': docs[:lim], 'files': files[:lim],
            'total': {'cases': len(cases), 'documents': len(docs), 'files': len(files)}}


# ---------------- admin: users / projects / audit ----------------
def _require_admin(request):
    username = require_user(request)
    if not is_admin(username):
        raise HTTPException(403, '需要管理员权限')
    return username


@app.get('/api/admin/users')
def admin_users(request: Request):
    _require_admin(request)
    users = load_users()
    return [{'username': u, 'role': user_role(v), 'role_label': ROLE_LABELS[user_role(v)],
             'disabled': bool(v.get('disabled')), 'created_at': v.get('created_at')}
            for u, v in sorted(users.items())]


@app.patch('/api/admin/users/{target}')
async def admin_update_user(target: str, request: Request):
    actor = _require_admin(request)
    body = await request.json()
    users = load_users()
    if target not in users:
        raise HTTPException(404, '用户不存在')
    if target == actor:
        raise HTTPException(400, '不能修改自己的角色或状态')
    role = body.get('role')
    disabled = body.get('disabled')
    if role is not None and role not in ROLE_LABELS:
        raise HTTPException(400, '非法角色')
    admins = [n for n, u in users.items() if user_role(u) == 'admin' and not u.get('disabled')]
    if user_role(users[target]) == 'admin' and len(admins) <= 1 and (role not in (None, 'admin') or disabled):
        raise HTTPException(400, '至少需要保留一个管理员')
    if role is not None:
        users[target]['role'] = role
        users[target]['is_admin'] = role == 'admin'
    if disabled is not None:
        users[target]['disabled'] = bool(disabled)
        if disabled:
            repo.delete_user_sessions(target)
    save_users(users)
    audit(request, actor, 'admin_user_update', 'user', target,
          {'role': role, 'disabled': disabled})
    return {'ok': True}


@app.get('/api/admin/projects')
def admin_projects(request: Request):
    _require_admin(request)
    counts = repo.project_case_counts()
    members = repo.all_project_members()
    names = sorted(set(counts) | set(members))
    return [{'name': n, 'case_count': counts.get(n, 0), 'members': members.get(n, [])} for n in names]


@app.post('/api/admin/projects/{name}/members')
async def admin_add_member(name: str, request: Request):
    actor = _require_admin(request)
    body = await request.json()
    member = (body.get('username') or '').strip()
    if member not in load_users():
        raise HTTPException(404, '用户不存在')
    repo.add_project_member(name, member)
    audit(request, actor, 'project_member_add', 'project', name, {'username': member})
    return {'ok': True}


@app.delete('/api/admin/projects/{name}/members/{member}')
def admin_remove_member(name: str, member: str, request: Request):
    actor = _require_admin(request)
    repo.remove_project_member(name, member)
    audit(request, actor, 'project_member_remove', 'project', name, {'username': member})
    return {'ok': True}


@app.get('/api/admin/audit')
def admin_audit(request: Request, limit: int = 100, actor: str = '', action: str = ''):
    _require_admin(request)
    return repo.list_audit(limit=limit, actor=actor or None, action=action or None)


@app.get('/api/admin/dingtalk')
def admin_get_dingtalk(request: Request):
    _require_admin(request)
    return dingtalk.public_config()


@app.post('/api/admin/dingtalk')
async def admin_set_dingtalk(request: Request):
    actor = _require_admin(request)
    body = await request.json()
    cfg = dingtalk.get_config()
    for k in ('corp_id', 'app_key', 'agent_id', 'redirect_uri'):
        if k in body and body[k] is not None:
            cfg[k] = str(body[k]).strip()
    if body.get('app_secret'):
        cfg['app_secret'] = str(body['app_secret']).strip()
    if body.get('clear_secret'):
        cfg['app_secret'] = ''
    if 'enabled' in body:
        cfg['enabled'] = bool(body['enabled'])
    dingtalk.save_config(cfg)
    audit(request, actor, 'admin_dingtalk_config', 'config', 'dingtalk',
          {'enabled': cfg['enabled'], 'app_key': cfg['app_key'][:8]})
    return {'ok': True, **dingtalk.public_config(cfg)}


# ---------------- admin: webhook notifications ----------------
@app.get('/api/admin/notify')
def admin_get_notify(request: Request):
    _require_admin(request)
    return notify.public_config()


@app.post('/api/admin/notify')
async def admin_set_notify(request: Request):
    actor = _require_admin(request)
    body = await request.json()
    cfg = notify.get_config()
    if 'webhook_url' in body and body['webhook_url'] is not None:
        cfg['webhook_url'] = str(body['webhook_url']).strip()
    if body.get('secret'):
        cfg['secret'] = str(body['secret']).strip()
    if body.get('clear_secret'):
        cfg['secret'] = ''
    if 'enabled' in body:
        cfg['enabled'] = bool(body['enabled'])
    notify.save_config(cfg)
    audit(request, actor, 'admin_notify_config', 'config', 'notify',
          {'enabled': cfg['enabled'], 'has_url': bool(cfg['webhook_url'])})
    return {'ok': True, **notify.public_config(cfg)}


@app.post('/api/admin/notify/test')
def admin_test_notify(request: Request):
    _require_admin(request)
    cfg = notify.get_config()
    if not cfg.get('webhook_url'):
        raise HTTPException(400, '未配置 Webhook 地址')
    ok, detail = notify.send(dict(cfg, enabled=True), '【车载日志问题定位】测试消息')
    return {'ok': ok, 'detail': detail}


@app.get('/api/admin/notify/rules')
def admin_get_notify_rules(request: Request):
    _require_admin(request)
    return {'rules': notify_rules(), 'events': NOTIFY_EVENTS}


@app.post('/api/admin/notify/rules')
async def admin_set_notify_rules(request: Request):
    actor = _require_admin(request)
    body = await request.json()
    rules = notify_rules()
    for channel in ('inapp', 'webhook'):
        src = body.get(channel)
        if isinstance(src, dict):
            for e in rules[channel]:
                if e in src:
                    rules[channel][e] = bool(src[e])
    repo.set_meta('notify_rules', rules)
    audit(request, actor, 'admin_notify_rules', 'config', 'notify', rules)
    return {'ok': True, 'rules': rules, 'events': NOTIFY_EVENTS}


# ---------------- admin: backup / restore ----------------
MAX_RESTORE_BYTES = 100 * 1024 * 1024


@app.get('/api/admin/backup')
def admin_backup(request: Request):
    actor = _require_admin(request)
    out_dir = os.path.join(DATA, 'backups')
    try:
        path, manifest = backup.make_backup(out_dir)
    except Exception as e:
        raise HTTPException(500, '生成备份失败：%s' % e)
    backup.prune_backups(out_dir)
    audit(request, actor, 'admin_backup', 'backup', None,
          {'filename': manifest['filename'], 'size': manifest['zip_size'],
           'counts': manifest['counts']})
    return FileResponse(path, filename=manifest['filename'], media_type='application/zip',
                        background=BackgroundTask(os.remove, path))


@app.post('/api/admin/restore')
async def admin_restore(request: Request, confirm: str = ''):
    actor = _require_admin(request)
    if confirm != 'RESTORE':
        raise HTTPException(400, '需要 confirm=RESTORE 参数确认恢复操作')
    body = await request.body()
    if not body:
        raise HTTPException(400, '没有收到备份文件')
    if len(body) > MAX_RESTORE_BYTES:
        raise HTTPException(413, '备份文件超过 100 MB')
    tmp_root = os.path.join(DATA, 'tmp')
    os.makedirs(tmp_root, exist_ok=True)
    zip_path = os.path.join(tmp_root, 'restore-%s.zip' % secrets.token_hex(4))
    with open(zip_path, 'wb') as f:
        f.write(body)
    try:
        result = backup.restore(zip_path)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, '恢复失败：%s' % e)
    finally:
        if os.path.exists(zip_path):
            os.remove(zip_path)
    audit(request, actor, 'admin_restore', 'backup', None,
          {'filename': result['manifest'].get('filename'), 'counts': result['restored_counts']})
    return {'ok': True, 'restored_counts': result['restored_counts'],
            'safety_backup': result['safety_backup'],
            'note': '数据库已恢复；原始日志文件不会被覆盖。如登录状态异常请重新登录。'}


# ---------------- case query helpers ----------------
def effective_result(case):
    """AI result merged with the manual (human-edited) overrides, if any."""
    result = json.loads(json.dumps(case.get('result') or {}))
    manual = case.get('manual_result') or {}
    if not manual:
        return result
    b = result.setdefault('boundary', {})
    if manual.get('conclusion'):
        b['conclusion'] = manual['conclusion']
    if manual.get('suspected_mechanism') is not None:
        result['suspected_mechanism'] = manual['suspected_mechanism']
    if manual.get('handoff') is not None:
        result['handoff'] = manual['handoff']
    if manual.get('next_steps'):
        result['next_steps'] = [x.strip() for x in re.split(r'[\r\n]+', manual['next_steps']) if x.strip()]
    result['_manual'] = {'edited_by': manual.get('edited_by'), 'edited_at': manual.get('edited_at')}
    return result


def result_for_source(case, source='effective'):
    """source='ai' -> raw AI result; otherwise AI + manual overrides."""
    if source == 'ai':
        return json.loads(json.dumps(case.get('result') or {}))
    return effective_result(case)


def case_brief(c):
    u = c.get('usage') or {}
    r = effective_result(c)
    return {
        'id': c.get('id'), 'title': c.get('title'), 'event_time': c.get('event_time'),
        'time_type': c.get('time_type'), 'project': c.get('project'), 'module': c.get('module'),
        'version_text': c.get('version_text') or '',
        'grade': c.get('grade'), 'status': c.get('status'), 'status_label': STATUS_LABELS.get(c.get('status'), c.get('status')),
        'output_mode': c.get('output_mode'), 'owner': c.get('owner'), 'assignee': c.get('assignee'),
        'created_at': c.get('created_at'), 'updated_at': c.get('updated_at'),
        'deleted_at': c.get('deleted_at'), 'version': c.get('version'),
        'merged_into': c.get('merged_into') or None,
        'has_manual_result': bool(c.get('manual_result')),
        'links': list(c.get('links') or []),
        'merged_from': list(c.get('merged_from') or []),
        'tokens_in': u.get('prompt_tokens', 0), 'tokens_out': u.get('completion_tokens', 0),
        'summary': (r.get('boundary') or {}).get('conclusion') or r.get('summary', ''),
    }


def query_cases(username, q='', project='', module='', status='', grade='', mine=0,
                assigned=0, deleted=False):
    items = []
    for c in repo.all_cases():
        try:
            c = _normalize_case(c)
        except Exception:
            continue
        if not c:
            continue
        if not is_admin(username) and not can_view_case(c, username):
            continue
        if bool(c.get('deleted_at')) != deleted:
            continue
        if not deleted and c.get('merged_into'):
            continue
        if mine and c.get('owner') != username:
            continue
        if assigned and c.get('assignee') != username:
            continue
        if project and c.get('project') != project:
            continue
        if module and c.get('module') != module:
            continue
        if status and c.get('status') != status:
            continue
        if grade and c.get('grade') != grade:
            continue
        if q:
            ql = q.lower()
            hay = ' '.join(str(c.get(k) or '') for k in ('title', 'symptom', 'project', 'module', 'id', 'owner', 'assignee')).lower()
            if ql not in hay:
                continue
        items.append(c)
    return items


def sort_cases(items, sort='updated_at', order='desc'):
    key = sort if sort in SORTABLE else 'updated_at'
    reverse = order != 'asc'
    items.sort(key=lambda c: str(c.get(key) or ''), reverse=reverse)
    return items


# ---------------- cases: list / facets / export ----------------
@app.get('/api/cases')
def list_cases(request: Request, q: str = '', project: str = '', module: str = '',
               status: str = '', grade: str = '', mine: int = 0, assigned: int = 0,
               page: int = 0, page_size: int = 20, sort: str = 'updated_at', order: str = 'desc'):
    username = require_user(request)
    items = sort_cases(query_cases(username, q, project, module, status, grade, mine, assigned, deleted=False),
                       sort, order)
    total = len(items)
    if page and page > 0:
        size = max(1, min(100, page_size))
        start = (page - 1) * size
        items = items[start:start + size]
    else:
        size = total or 0
    return {'items': [case_brief(c) for c in items], 'total': total,
            'page': page or 1, 'page_size': size or len(items)}


@app.get('/api/cases/trash')
def trash_cases(request: Request, page: int = 1, page_size: int = 20):
    username = require_user(request)
    admin = is_admin(username)
    items = query_cases(username, deleted=True)
    if not admin:
        items = [c for c in items if c.get('owner') == username]
    items = sort_cases(items, 'updated_at', 'desc')
    total = len(items)
    size = max(1, min(100, page_size))
    items = items[(max(1, page) - 1) * size:max(1, page) * size]
    return {'items': [case_brief(c) for c in items], 'total': total,
            'page': max(1, page), 'page_size': size}


@app.get('/api/cases/facets')
def facets(request: Request):
    require_user(request)
    projects, modules, statuses = set(), set(), set()
    for c in query_cases(current_user(request)):
        if c.get('project'):
            projects.add(c['project'])
        if c.get('module'):
            modules.add(c['module'])
        if c.get('status'):
            statuses.add(c['status'])
    return {'projects': sorted(projects), 'modules': sorted(modules),
            'statuses': sorted(statuses),
            'status_labels': STATUS_LABELS,
            'transitions': TRANSITIONS, 'manual_targets': sorted(MANUAL_TARGETS)}


@app.get('/api/cases/export.xlsx')
def export_cases(request: Request, q: str = '', project: str = '', module: str = '',
                 status: str = '', grade: str = '', mine: int = 0, assigned: int = 0):
    username = require_user(request)
    items = sort_cases(query_cases(username, q, project, module, status, grade, mine, assigned, deleted=False),
                       'updated_at', 'desc')
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = '问题BUG'
    headers = ['BUGID', '标题', '项目', '模块', '问题时间', '时间口径', '分级', '状态',
               '负责人', '当前指派', '创建时间', '更新时间', '关联BUG', '合并状态',
               '输入tokens', '输出tokens', '结论/定界']
    ws.append(headers)
    thin = Side(style='thin', color='C9C9C9')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for c in range(1, len(headers) + 1):
        cell = ws.cell(1, c)
        cell.font = Font(name='微软雅黑', size=10.5, bold=True, color='7F0000')
        cell.fill = PatternFill('solid', fgColor='FBE5E5')
        cell.alignment = Alignment(wrap_text=True, vertical='center', horizontal='center')
        cell.border = border
    for c in items:
        b = case_brief(c)
        if b.get('merged_into'):
            merge_state = '已合并到 %s' % b['merged_into']
        elif b.get('merged_from'):
            merge_state = '含 %d 个合并BUG' % len(b['merged_from'])
        else:
            merge_state = '无'
        ws.append([b['id'], b['title'], b.get('project') or '', b.get('module') or '',
                   b.get('event_time') or '', '设备时间' if b.get('time_type') == 'device' else 'PC时间',
                   b.get('grade') or '', b.get('status_label') or '', b.get('owner') or '',
                   b.get('assignee') or '', b.get('created_at') or '', b.get('updated_at') or '',
                   ','.join(b.get('links') or []), merge_state,
                   b.get('tokens_in') or 0, b.get('tokens_out') or 0, (b.get('summary') or '')[:300]])
    widths = [30, 30, 14, 14, 20, 10, 8, 12, 10, 10, 20, 20, 30, 20, 10, 10, 60]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.font = Font(name='微软雅黑', size=9.5)
            cell.alignment = Alignment(wrap_text=True, vertical='top')
            cell.border = border
    ws.freeze_panes = 'A2'
    out = os.path.join(DATA, 'cases-export.xlsx')
    wb.save(out)
    audit(request, username, 'cases_export', 'export', None,
          {'q': q, 'project': project, 'module': module, 'status': status, 'grade': grade,
           'mine': mine, 'assigned': assigned, 'rows': len(items)})
    return FileResponse(out, filename='cases-export.xlsx')


# ---------------- cases: create / update / delete ----------------
@app.post('/api/cases')
async def create_case(request: Request):
    username = require_user(request)
    body = await request.json()
    if not body.get('title'):
        raise HTTPException(400, 'title required')
    raw_time = (body.get('event_time') or '').strip()
    canon_time = timeutil.canonical_event_time(raw_time)
    if not canon_time:
        raise HTTPException(400, '问题时间格式无法识别，请用“2026-11-24 18:47:21”或'
                                '“2026年11月24日 18点47分21秒”')
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    slug = re.sub(r'[^a-zA-Z0-9]+', '-', body.get('title', ''))[:24].strip('-').lower()
    # Always append a random suffix: Chinese titles reduce to the same slug (or empty),
    # so timestamp+slug alone can collide for two cases created in the same second.
    cid = stamp + '-' + (slug[:16] if slug else 'case') + '-' + secrets.token_hex(3)
    while repo.get_case(cid):
        cid = stamp + '-' + (slug[:16] if slug else 'case') + '-' + secrets.token_hex(3)
    os.makedirs(os.path.join(CASES_DIR, cid, 'raw'), exist_ok=True)
    os.makedirs(os.path.join(CASES_DIR, cid, 'txt'), exist_ok=True)
    assignee = (body.get('assignee') or '').strip() or username
    case = {
        'id': cid,
        'title': (body.get('title') or '').strip(),
        'event_time': canon_time,
        'event_time_raw': raw_time if raw_time != canon_time else '',
        'time_type': body.get('time_type') or 'pc',
        'project': (body.get('project') or '').strip(),
        'module': (body.get('module') or '').strip(),
        'version': 1,
        'version_text': str(body.get('version_text') or body.get('version') or '').strip(),
        'owner': username,
        'assignee': assignee,
        'created_at': now_str(),
        'updated_at': now_str(),
        'deleted_at': None,
        'deleted_by': None,
        'status': 'created',
        'status_history': [{'from': None, 'to': 'created', 'by': username, 'at': now_str(), 'reason': '创建BUG'}],
        'events': [],
        'comments': [],
        'analysis_ids': [],
        'active_analysis': None,
        'files': [],
        'result': None,
        'preprocess': None,
        'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'calls': 0},
        'output_mode': body.get('output_mode') or 'lite',
        'logs': [],
        'symptom': (body.get('symptom') or '').strip(),
        'grade': body.get('grade') or 'P1',
    }
    add_event(case, username, 'create', title=case['title'])
    save_case(case)
    audit(request, username, 'case_create', 'case', cid, {'title': case['title'], 'project': case.get('project')})
    return case


@app.patch('/api/cases/{cid}')
async def update_case(cid: str, request: Request):
    username = require_user(request)
    body = await request.json()
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG已删除，请先恢复')
    if case.get('status') == 'analyzing':
        raise HTTPException(409, '分析中不能编辑，请先取消分析')
    if 'version' in body and int(body['version']) != int(case.get('version') or 0):
        raise HTTPException(409, 'BUG已被他人修改，请刷新后重试')
    if 'event_time' in body and body['event_time'] is not None:
        raw_time = str(body['event_time']).strip()
        canon = timeutil.canonical_event_time(raw_time)
        if not canon:
            raise HTTPException(400, '问题时间格式无法识别，请用“2026-11-24 18:47:21”或'
                                    '“2026年11月24日 18点47分21秒”')
        body['event_time'] = canon
        if raw_time != canon:
            body['event_time_raw'] = raw_time
    changed = {}

    def fn(c):
        if 'event_time_raw' in body:
            c['event_time_raw'] = body['event_time_raw']
        for k in ('title', 'event_time', 'time_type', 'project', 'module', 'symptom', 'grade', 'output_mode'):
            if k in body and body[k] is not None and str(body[k]).strip() != str(c.get(k) or '').strip():
                changed[k] = body[k]
                c[k] = str(body[k]).strip()
        if 'version_text' in body and body['version_text'] is not None:
            changed['version_text'] = body['version_text']
            c['version_text'] = str(body['version_text']).strip()
        if 'assignee' in body and body['assignee']:
            target = str(body['assignee']).strip()
            if target not in load_users():
                raise HTTPException(400, '指派用户不存在')
            if target != c.get('assignee'):
                changed['assignee'] = target
                c['assignee'] = target
        if changed:
            if ('event_time' in changed or 'time_type' in changed) and c.get('preprocess'):
                c['preprocess']['stale'] = True
                changed['preprocess_stale'] = True
            add_event(c, username, 'update', fields=changed)

    updated = mutate_case(cid, fn)
    audit(request, username, 'case_update', 'case', cid, {'fields': list(changed)})
    return updated


@app.post('/api/cases/{cid}/assign')
async def assign_case(cid: str, request: Request):
    username = require_user(request)
    body = await request.json()
    target = (body.get('assignee') or '').strip()
    if target not in load_users():
        raise HTTPException(400, '指派用户不存在')
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG已删除')
    if case.get('status') == 'analyzing':
        raise HTTPException(409, '分析中不能指派')

    def fn(c):
        old = c.get('assignee')
        c['assignee'] = target
        add_event(c, username, 'assign', assignee=target, previous=old)
    result = mutate_case(cid, fn)
    audit(request, username, 'case_assign', 'case', cid, {'assignee': target})
    if target != username:
        push_user_notification(target, 'assign', '你被指派了BUG：%s' % (result.get('title') or cid),
                               '来自 %s' % username, cid)
    return result


@app.delete('/api/cases/{cid}')
def delete_case(cid: str, request: Request, hard: int = 0):
    username = require_user(request)
    case = load_case(cid)
    if hard:
        if not is_admin(username):
            raise HTTPException(403, '只有管理员可以彻底删除')
        if case.get('status') == 'analyzing':
            cancel_running(cid, username)
        shutil.rmtree(case_dir(cid), ignore_errors=True)
        repo.delete_case(cid)
        audit(request, username, 'case_delete_hard', 'case', cid)
        return {'ok': True, 'hard': True}
    require_edit(case, username)
    if case.get('deleted_at'):
        return {'ok': True}
    if case.get('status') == 'analyzing':
        cancel_running(cid, username)

    def fn(c):
        c['deleted_at'] = now_str()
        c['deleted_by'] = username
        add_event(c, username, 'delete')
    mutate_case(cid, fn)
    audit(request, username, 'case_delete', 'case', cid)
    return {'ok': True}


@app.post('/api/cases/{cid}/restore')
def restore_case(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if not case.get('deleted_at'):
        return {'ok': True}

    def fn(c):
        c['deleted_at'] = None
        c['deleted_by'] = None
        add_event(c, username, 'restore')
    restored = mutate_case(cid, fn)
    audit(request, username, 'case_restore', 'case', cid)
    return restored


@app.post('/api/cases/{cid}/status')
async def set_status(cid: str, request: Request):
    username = require_user(request)
    body = await request.json()
    target = body.get('status')
    reason = (body.get('reason') or '').strip()
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG已删除')
    if target not in MANUAL_TARGETS:
        raise HTTPException(400, '不允许手动设置为 %s' % target)
    cur = case.get('status')
    if target not in TRANSITIONS.get(cur, []):
        raise HTTPException(400, '不允许从「%s」变更为「%s」' % (
            STATUS_LABELS.get(cur, cur), STATUS_LABELS.get(target, target)))
    if case.get('status') == 'analyzing':
        raise HTTPException(409, '分析中不能变更状态')

    def fn(c):
        c['status'] = target
        c.setdefault('status_history', []).append(
            {'from': cur, 'to': target, 'by': username, 'at': now_str(), 'reason': reason})
        add_event(c, username, 'status', **{'from': cur, 'to': target, 'reason': reason})
    updated = mutate_case(cid, fn)
    audit(request, username, 'case_status', 'case', cid, {'from': cur, 'to': target, 'reason': reason})
    notify_case_status(updated, username, cur, target)
    return updated


# ---------------- files ----------------
@app.post('/api/cases/{cid}/upload')
async def upload(cid: str, req: Request, name: str):
    username = require_user(req)
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG已删除')
    if case.get('active_analysis') or case.get('status') in ('analyzing', 'preprocessing'):
        raise HTTPException(409, '分析/预处理进行中，暂不能修改附件')
    if not name or '/' in name or '\\' in name or name in ('.', '..'):
        raise HTTPException(400, 'bad file name')
    files = case.get('files') or []
    if len(files) >= MAX_FILES and all(x['name'] != name for x in files):
        raise HTTPException(400, '单案最多 %d 个文件' % MAX_FILES)
    raw = os.path.join(case_dir(cid), 'raw', name)
    tmp = raw + '.part'
    limit = MAX_UPLOAD_MB * 1024 * 1024
    total = 0
    try:
        with open(tmp, 'wb') as f:
            async for chunk in req.stream():
                total += len(chunk)
                if total > limit:
                    raise HTTPException(413, '文件超过 %d MB 限制（可用 TRIAGE_MAX_UPLOAD_MB 调整）' % MAX_UPLOAD_MB)
                f.write(chunk)
        if total == 0:
            raise HTTPException(400, 'empty file')
        os.replace(tmp, raw)
    except HTTPException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    except Exception as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise HTTPException(500, '上传失败：%s' % e)
    kind = kind_of(name)

    def fn(c):
        c['files'] = [x for x in c.get('files') or [] if x['name'] != name]
        c['files'].append({'name': name, 'size': total, 'kind': kind,
                           'uploaded_by': username, 'uploaded_at': now_str()})
        if c.get('preprocess'):
            c['preprocess']['stale'] = True
        add_event(c, username, 'upload', file=name, size=total)
    result = mutate_case(cid, fn)
    audit(req, username, 'file_upload', 'case', cid, {'file': name, 'size': total})
    return result


@app.delete('/api/cases/{cid}/files')
def delete_file(cid: str, request: Request, name: str):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG已删除')
    if case.get('active_analysis') or case.get('status') in ('analyzing', 'preprocessing'):
        raise HTTPException(409, '分析/预处理进行中，暂不能修改附件')
    if not any(x['name'] == name for x in case.get('files') or []):
        raise HTTPException(404, '文件不存在')
    raw = os.path.join(case_dir(cid), 'raw', name)
    if os.path.exists(raw):
        os.remove(raw)
    for suffix in (name + '.txt', 'slice_' + name + '.txt', 'pcap_' + name + '.txt'):
        p = os.path.join(case_dir(cid), 'txt', suffix)
        if os.path.exists(p):
            os.remove(p)

    def fn(c):
        c['files'] = [x for x in c.get('files') or [] if x['name'] != name]
        if c.get('preprocess'):
            c['preprocess']['stale'] = True
        add_event(c, username, 'delete_file', file=name)
    result = mutate_case(cid, fn)
    audit(request, username, 'file_delete', 'case', cid, {'file': name})
    return result


@app.get('/api/cases/{cid}/files/download')
def download_file(cid: str, request: Request, name: str):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    if not any(x['name'] == name for x in case.get('files') or []):
        raise HTTPException(404, '文件不存在')
    p = os.path.join(case_dir(cid), 'raw', name)
    if not os.path.exists(p):
        raise HTTPException(404, '文件已被删除')
    return FileResponse(p, filename=name, media_type='application/octet-stream')


PREVIEW_MAX_LINES = 2000
PREVIEW_MAX_BYTES = 512 * 1024


def _decode_preview_line(raw):
    for enc in ('utf-8', 'gbk'):
        try:
            return raw.decode(enc).rstrip('\r\n')
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', 'replace').rstrip('\r\n')


def _preview_lines(path, max_lines):
    out, truncated, total_bytes = [], False, 0
    with open(path, 'rb') as f:
        for _ in range(max_lines):
            raw = f.readline()
            if not raw:
                break
            total_bytes += len(raw)
            out.append(_decode_preview_line(raw))
            if total_bytes > PREVIEW_MAX_BYTES:
                truncated = True
                break
        else:
            if f.read(1):
                truncated = True
    return out, truncated


@app.get('/api/cases/{cid}/files/preview')
def preview_file(cid: str, request: Request, name: str, lines: int = 500):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    meta = next((x for x in case.get('files') or [] if x['name'] == name), None)
    if not meta:
        raise HTTPException(404, '文件不存在')
    kind = meta.get('kind')
    cdir = case_dir(cid)
    if kind == 'rtf':
        candidates = [('converted', os.path.join(cdir, 'txt', name + '.txt')),
                      ('raw', os.path.join(cdir, 'raw', name))]
    elif kind == 'pcap':
        candidates = [('pcap_summary', os.path.join(cdir, 'txt', 'pcap_' + name + '.txt')),
                      ('raw', os.path.join(cdir, 'raw', name))]
    else:
        candidates = [('raw', os.path.join(cdir, 'raw', name)),
                      ('slice', os.path.join(cdir, 'txt', 'slice_' + name + '.txt'))]
    chosen = next(((source, p) for source, p in candidates if os.path.exists(p)), None)
    if not chosen:
        raise HTTPException(404, '文件已被删除，或尚未生成可预览内容')
    source, path = chosen
    max_lines = max(1, min(PREVIEW_MAX_LINES, int(lines or 500)))
    try:
        preview, truncated = _preview_lines(path, max_lines)
    except OSError as e:
        raise HTTPException(500, '读取文件失败：%s' % e)
    return {'name': name, 'kind': kind, 'source': source,
            'shown': len(preview), 'truncated': truncated,
            'bytes': os.path.getsize(path), 'lines': preview}


# ---------------- comments / events ----------------
@app.get('/api/cases/{cid}/comments')
def get_comments(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    return case.get('comments') or []


@app.post('/api/cases/{cid}/comments')
async def add_comment(cid: str, request: Request):
    username = require_user(request)
    body = await request.json()
    content = (body.get('content') or '').strip()
    if not content:
        raise HTTPException(400, '评论不能为空')
    if len(content) > MAX_COMMENT_LEN:
        raise HTTPException(400, '评论超过 %d 字' % MAX_COMMENT_LEN)
    case = load_case(cid)
    require_view(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG已删除')

    def fn(c):
        c.setdefault('comments', []).append({
            'id': secrets.token_hex(6), 'author': username, 'content': content, 'at': now_str()})
        add_event(c, username, 'comment', content=content[:80])
    result = mutate_case(cid, fn)
    audit(request, username, 'case_comment', 'case', cid, {'chars': len(content)})
    notify_case_comment(result, username, content)
    return result


@app.get('/api/cases/{cid}/events')
def get_events(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    return list(reversed(case.get('events') or []))


# ---------------- preprocess / analysis ----------------
def _parse_window_options(body):
    """Validate optional preprocessing window overrides from the request body."""
    if not isinstance(body, dict):
        return {}
    out = {}
    for key, default, lo, hi, label in (
            ('window_before_min', timeutil.WINDOW_BEFORE_MIN, 1, timeutil.WINDOW_BEFORE_MAX, '前'),
            ('window_after_min', timeutil.WINDOW_AFTER_MIN, 1, timeutil.WINDOW_AFTER_MAX, '后')):
        if key not in body or body[key] is None or body[key] == '':
            out[key] = default
            continue
        val = body[key]
        if isinstance(val, bool) or isinstance(val, float):
            raise HTTPException(400, '%s分钟必须是整数' % label)
        try:
            num = int(str(val).strip())
        except (TypeError, ValueError):
            raise HTTPException(400, '%s分钟必须是整数' % label)
        if str(val).strip() != str(num):
            raise HTTPException(400, '%s分钟必须是整数' % label)
        if num < lo or num > hi:
            raise HTTPException(400, '%s分钟需在 %d~%d 之间' % (label, lo, hi))
        out[key] = num
    return out


@app.post('/api/cases/{cid}/preprocess')
async def preprocess(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG已删除')
    if case.get('status') == 'analyzing' or case.get('active_analysis'):
        raise HTTPException(409, '分析中不能重新预处理')
    try:
        body = await request.json()
    except Exception:
        body = {}
    options = _parse_window_options(body if isinstance(body, dict) else {})

    def mark(c):
        c['status'] = 'preprocessing'
        add_event(c, username, 'preprocess_start',
                  window_before_min=options.get('window_before_min'),
                  window_after_min=options.get('window_after_min'))
    case = mutate_case(cid, mark)
    try:
        info = pipeline.preprocess(case, user_settings(username), case_dir(cid), options=options)

        def done(c):
            c['preprocess'] = info
            c['status'] = 'preprocessed'
            c.setdefault('status_history', []).append(
                {'from': 'preprocessing', 'to': 'preprocessed', 'by': username, 'at': now_str(), 'reason': '预处理完成'})
            add_event(c, username, 'preprocess_done', window=info.get('window'),
                      evidence_chars=info.get('evidence_chars'), warnings=info.get('warnings') or [],
                      options=info.get('options'))
        result = mutate_case(cid, done)
        audit(request, username, 'case_preprocess', 'case', cid,
              {'window': info.get('window'), 'evidence_chars': info.get('evidence_chars'),
               'warnings': info.get('warnings') or [], 'options': info.get('options')})
        return {'ok': True, 'preprocess': result.get('preprocess')}
    except Exception as e:
        def fail(c):
            c['status'] = 'error'
            c['error'] = str(e)
            add_event(c, username, 'preprocess_error', error=str(e)[:200])
        mutate_case(cid, fail)
        if isinstance(e, pipeline.PreprocessError):
            raise HTTPException(400, str(e))
        raise HTTPException(500, str(e))


def _watchdog(cid, aid, started):
    while True:
        time.sleep(5)
        try:
            c = load_case(cid)
        except HTTPException:
            update_analysis(cid, aid, status='error', finished_at=now_str(), error='BUG已删除')
            return
        if c.get('active_analysis') != aid:
            return
        if time.time() - started > pipeline.ANALYZE_TIMEOUT_SEC:
            msg = '分析超时（>%d 秒），已自动停止；可重试或换更快的模型' % pipeline.ANALYZE_TIMEOUT_SEC

            def fn(c2):
                c2['active_analysis'] = None
                if c2.get('status') == 'analyzing':
                    c2['status'] = 'error'
                    c2['error'] = msg
                add_event(c2, 'system', 'analyze_timeout', analysis_id=aid)
            updated = mutate_case(cid, fn)
            update_analysis(cid, aid, status='error', finished_at=now_str(), error=msg)
            for u in case_recipients(updated):
                push_user_notification(u, 'analysis_error', '分析超时：%s' % (updated.get('title') or cid),
                                       msg, cid)
            return


def _analyze_worker(cid, settings, aid, started, knowledge_text='', profile=None,
                    user_context='', chat_message_id=None):
    acquired = False
    prog = {'phase': 'queued', 'message': '排队中…', 'text': '', 'reasoning': '', 'last': 0.0}

    def progress_cb(phase, message='', text='', kind='content'):
        if phase == 'delta':
            if kind == 'reasoning':
                prog['reasoning'] = (prog['reasoning'] + (text or ''))[-4000:]
            else:
                prog['text'] = (prog['text'] + (text or ''))[-4000:]
            phase = prog['phase']
        else:
            prog['phase'] = phase
            prog['message'] = message or ''
            if phase in ('analysis', 'analysis_retry', 'json', 'json_retry', 'json_repair'):
                prog['text'] = ''
            if phase.startswith('retrieval'):
                prog['text'] = ''
                prog['reasoning'] = ''
        now = time.time()
        if now - prog['last'] < 1.0:
            return
        prog['last'] = now
        try:
            update_analysis(cid, aid, phase=phase, progress_message=prog['message'],
                            progress_text=prog['text'], reasoning_text=prog['reasoning'],
                            progress_updated_at=now_str())
        except HTTPException:
            pass

    mock = bool(settings.get('mock'))
    if not mock:
        try:
            update_analysis(cid, aid, phase='queued', progress_message='排队中…',
                            progress_updated_at=now_str())
        except HTTPException:
            pass
        acquired = _analyze_sem.acquire(timeout=max(30, min(300, pipeline.ANALYZE_TIMEOUT_SEC)))
        if not acquired:
            msg = '分析队列繁忙（并发上限 %d），请稍后重试' % ANALYZE_CONCURRENCY
            try:
                update_analysis(cid, aid, status='error', finished_at=now_str(), error=msg)

                def fn(c2):
                    c2['active_analysis'] = None
                    if c2.get('status') == 'analyzing':
                        c2['status'] = 'error'
                        c2['error'] = msg
                mutate_case(cid, fn)
            except HTTPException:
                pass
            return
        try:
            update_analysis(cid, aid, phase='starting', progress_message='准备分析…')
            c0 = load_case(cid)
            if c0.get('deleted_at') or c0.get('active_analysis') != aid:
                update_analysis(cid, aid, status='cancelled', finished_at=now_str(),
                                error='已取消或超时')
                _analyze_sem.release()
                acquired = False
                return
        except HTTPException:
            pass
    try:
        case = load_case(cid)
        if mock:
            ev = open(os.path.join(case_dir(cid), 'txt', 'evidence.txt'), encoding='utf-8', errors='replace').read()
            result, usage = pipeline.mock_result(case, ev, case_dir(cid)), {'prompt_tokens': 0, 'completion_tokens': 0}
        else:
            result, usage, _ = pipeline.analyze(case, settings, case_dir(cid), knowledge_text=knowledge_text,
                                                deadline=started + pipeline.ANALYZE_TIMEOUT_SEC,
                                                profile=profile, progress_cb=progress_cb,
                                                user_context=user_context)
        c = load_case(cid)
        if c.get('deleted_at'):
            update_analysis(cid, aid, status='cancelled', finished_at=now_str(), error='BUG已删除')
            return
        if c.get('active_analysis') != aid:
            update_analysis(cid, aid, status='cancelled', finished_at=now_str(), error='已取消或超时')
            return
        duration = int((time.time() - started) * 1000)
        update_analysis(cid, aid, status='done', result=result, usage=usage,
                        finished_at=now_str(), duration_ms=duration, profile=profile)

        def fn(c2):
            c2['result'] = result
            u = c2.get('usage') or {}
            c2['usage'] = {
                'prompt_tokens': u.get('prompt_tokens', 0) + usage.get('prompt_tokens', 0),
                'completion_tokens': u.get('completion_tokens', 0) + usage.get('completion_tokens', 0),
                'calls': u.get('calls', 0) + 1,
            }
            c2['active_analysis'] = None
            if c2.get('status') == 'analyzing':
                c2['status'] = 'done'
                c2.setdefault('status_history', []).append(
                    {'from': 'analyzing', 'to': 'done', 'by': 'system', 'at': now_str(), 'reason': '分析完成'})
            c2.setdefault('analysis_ids', []).append(aid)
            if chat_message_id:
                summary = (result.get('summary')
                           or (result.get('boundary') or {}).get('conclusion') or '分析完成')
                c2.setdefault('chat', []).append({
                    'id': secrets.token_hex(6), 'role': 'assistant',
                    'content': summary[:2000], 'at': now_str(), 'by': 'system',
                    'analysis_id': aid,
                })
                c2['chat'] = (c2.get('chat') or [])[-100:]
            add_event(c2, 'system', 'analyze_done', analysis_id=aid,
                      tokens=usage.get('prompt_tokens', 0) + usage.get('completion_tokens', 0))
        updated = mutate_case(cid, fn)
        for u in case_recipients(updated):
            push_user_notification(u, 'analysis', '分析完成：%s' % (updated.get('title') or cid),
                                   '模式 %s · %s tokens' % (
                                       pipeline.profile_label(profile or updated.get('analysis_profile')),
                                       (usage.get('prompt_tokens', 0) + usage.get('completion_tokens', 0))),
                                   cid)
    except ai.AIJSONError as e:
        meta = getattr(e, 'meta', {}) or {}
        msg = 'AI 返回内容不是合法 JSON，已自动重试/修复仍失败：%s' % str(e)
        try:
            update_analysis(cid, aid, status='error', finished_at=now_str(),
                            error=msg[:500], raw_content=(e.raw or '')[:8000], meta=meta,
                            analysis_md=(meta.get('analysis_md') or '')[:8000],
                            usage=meta.get('usage'))
            c = load_case(cid)
            if c.get('active_analysis') == aid:
                def fn(c2):
                    c2['active_analysis'] = None
                    if c2.get('status') == 'analyzing':
                        c2['status'] = 'error'
                        c2['error'] = msg[:300]
                    add_event(c2, 'system', 'analyze_error', analysis_id=aid, error=msg[:200])
                updated = mutate_case(cid, fn)
                for u in case_recipients(updated):
                    push_user_notification(u, 'analysis_error', '分析失败：%s' % (updated.get('title') or cid),
                                           '模型返回不是合法 JSON（原始输出已保存，可在历史分析查看）', cid)
        except HTTPException:
            pass
    except Exception as e:
        update_analysis(cid, aid, status='error', finished_at=now_str(), error=str(e)[:500])
        try:
            c = load_case(cid)
            if c.get('active_analysis') == aid:
                def fn(c2):
                    c2['active_analysis'] = None
                    if c2.get('status') == 'analyzing':
                        c2['status'] = 'error'
                        c2['error'] = str(e)
                    add_event(c2, 'system', 'analyze_error', analysis_id=aid, error=str(e)[:200])
                updated = mutate_case(cid, fn)
                for u in case_recipients(updated):
                    push_user_notification(u, 'analysis_error', '分析失败：%s' % (updated.get('title') or cid),
                                           str(e)[:200], cid)
        except HTTPException:
            pass
    finally:
        if acquired:
            _analyze_sem.release()


def _start_analysis(cid, username, profile=None, user_context='', chat_message_id=None):
    """Shared validation/launch used by /analyze and /chat."""
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG 已删除')
    profile = profile if profile in pipeline.PROFILES else pipeline.profile_for_case(case)
    case['output_mode'] = 'full'
    case['analysis_profile'] = profile
    if not case.get('files'):
        raise HTTPException(400, '请先上传日志文件')
    pre = case.get('preprocess') or {}
    if not pre.get('window'):
        raise HTTPException(400, '还没有有效的预处理结果，请先点「预处理」；'
                                '若问题时间格式不规范，请先改正后重新预处理')
    if pre.get('stale'):
        raise HTTPException(409, '附件或问题时间已变化，请先重新预处理后再分析')
    file_infos = pre.get('files') or []
    has_lines = any((f.get('lines_in_window') or 0) > 0 for f in file_infos)
    has_pcap = any(f.get('kind') == 'pcap' for f in file_infos)
    if not has_lines and not has_pcap:
        raise HTTPException(400, '时间窗内没有日志行，请检查问题时间与日志时间是否一致后重新预处理')
    settings = user_settings(username)
    if not settings.get('api_key') and settings.get('provider') != 'ollama' and not settings.get('mock'):
        raise HTTPException(400, '未配置模型 API Key，请先到「设置」填写')
    if case.get('active_analysis') or case['status'] == 'analyzing':
        raise HTTPException(409, '正在分析中')
    lifecycle = case['status'] in MANUAL_TARGETS
    started = time.time()
    aid = datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(2)
    knowledge_text, used_docs = '', []
    try:
        knowledge_text, used_docs = knowledge.retrieve(case)
    except Exception:
        pass
    save_analysis(cid, {
        'id': aid, 'case_id': cid, 'mode': 'full', 'profile': profile,
        'provider': settings.get('provider'), 'model': settings.get('model'),
        'status': 'running', 'created_by': username, 'started_at': now_str(),
        'finished_at': None, 'duration_ms': None, 'usage': None, 'error': None,
        'result': None, 'case_version': case.get('version'),
        'knowledge_docs': used_docs,
        'user_context': (user_context or '')[:4000],
        'chat_message_id': chat_message_id,
    })

    def fn(c):
        c['output_mode'] = 'full'
        c['analysis_profile'] = profile
        c['active_analysis'] = aid
        # A fresh analysis invalidates the previous "located" confirmation/report.
        if c.get('located') or c.get('report'):
            c['located'] = False
            c['located_at'] = None
            c['located_by'] = None
            c['report'] = None
            add_event(c, 'system', 'locate_reset', reason='新一轮分析，重置定位确认')
        if not lifecycle:
            c['status'] = 'analyzing'
            c['error'] = None
        if chat_message_id:
            for msg in c.get('chat') or []:
                if msg.get('id') == chat_message_id:
                    msg['analysis_id'] = aid
                    break
        add_event(c, username, 'analyze_start', mode='full', profile=profile,
                  analysis_id=aid, chat_message_id=chat_message_id)
    mutate_case(cid, fn)
    threading.Thread(target=_analyze_worker,
                     args=(cid, dict(settings), aid, started, knowledge_text, profile,
                           user_context, chat_message_id), daemon=True).start()
    threading.Thread(target=_watchdog, args=(cid, aid, started), daemon=True).start()
    return {'ok': True, 'status': 'analyzing', 'analysis_id': aid, 'profile': profile,
            'lifecycle': lifecycle, 'mode': 'full',
            'provider': settings.get('provider'), 'model': settings.get('model'),
            'knowledge_docs': used_docs}


@app.post('/api/cases/{cid}/analyze')
async def analyze(cid: str, request: Request):
    username = require_user(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    profile = None
    if isinstance(body, dict) and body.get('profile'):
        p = str(body.get('profile')).strip().lower()
        if p in pipeline.PROFILES:
            profile = p
    result = _start_analysis(cid, username, profile=profile)
    audit(request, username, 'case_analyze', 'case', cid,
          {'profile': result.get('profile'), 'analysis_id': result.get('analysis_id'),
           'provider': result.get('provider'), 'model': result.get('model'),
           'knowledge_docs': [d.get('id') for d in result.get('knowledge_docs') or []]})
    return result


@app.get('/api/cases/{cid}/chat')
def get_chat(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    return {'messages': case.get('chat') or []}


@app.post('/api/cases/{cid}/chat')
async def post_chat(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG 已删除')
    try:
        body = await request.json()
    except Exception:
        body = {}
    text = (body.get('message') or '').strip() if isinstance(body, dict) else ''
    if not text:
        raise HTTPException(400, '请输入补充信息或定位方向')
    if len(text) > 2000:
        raise HTTPException(400, '补充信息过长（上限 2000 字）')
    files = body.get('files') if isinstance(body, dict) else None
    files = [str(x) for x in files if str(x).strip()] if isinstance(files, list) else []
    known = {f['name'] for f in case.get('files', [])}
    unknown = [x for x in files if x not in known]
    if unknown:
        raise HTTPException(400, '文件不在该 BUG 的附件中：%s' % ', '.join(unknown[:5]))
    if case.get('active_analysis') or case['status'] == 'analyzing':
        raise HTTPException(409, '正在分析中，请等待本轮结束后再补充')
    msg = {'id': secrets.token_hex(6), 'role': 'user', 'content': text, 'at': now_str(),
           'by': username, 'files': files}

    def fn(c):
        c.setdefault('chat', []).append(msg)
        c['chat'] = (c.get('chat') or [])[-100:]
        add_event(c, username, 'chat', role='user', files=files)
    mutate_case(cid, fn)
    # New/changed materials: re-run deterministic preprocess before analysis.
    try:
        case = load_case(cid)
        pre = case.get('preprocess') or {}
        if files or not pre.get('window'):
            info = pipeline.preprocess(case, user_settings(username), case_dir(cid))

            def done(c):
                c['preprocess'] = info
                c['status'] = 'preprocessed'
                add_event(c, username, 'preprocess_done', window=info.get('window'),
                          evidence_chars=info.get('evidence_chars'))
            mutate_case(cid, done)
    except pipeline.PreprocessError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, '重新预处理失败：%s' % e)
    case = load_case(cid)
    prev = case.get('result') or {}
    prev_conclusion = (prev.get('boundary') or {}).get('conclusion') or prev.get('summary') or ''
    user_context = ''
    if prev_conclusion:
        user_context += '上一轮分析结论：%s\n' % prev_conclusion[:1500]
    user_context += '用户补充/定位方向：' + text
    if files:
        user_context += '\n用户指定/补充的文件：' + ', '.join(files)
    result = _start_analysis(cid, username, profile='auto', user_context=user_context,
                             chat_message_id=msg['id'])
    audit(request, username, 'case_chat', 'case', cid,
          {'analysis_id': result.get('analysis_id'), 'files': files,
           'message_chars': len(text)})
    return {'ok': True, 'chat_message_id': msg['id'],
            'analysis_id': result.get('analysis_id'), 'profile': result.get('profile'),
            'status': 'analyzing'}


@app.post('/api/cases/{cid}/locate')
async def locate(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG 已删除')
    try:
        body = await request.json()
    except Exception:
        body = {}
    confirmed = bool(body.get('confirmed', True)) if isinstance(body, dict) else True

    def fn(c):
        c['located'] = confirmed
        c['located_at'] = now_str() if confirmed else None
        c['located_by'] = username if confirmed else None
        if not confirmed:
            c['report'] = None
        add_event(c, username, 'locate_confirm' if confirmed else 'locate_undo')
    updated = mutate_case(cid, fn)
    audit(request, username, 'case_locate', 'case', cid, {'located': confirmed})
    return {'ok': True, 'located': confirmed, 'located_at': updated.get('located_at'),
            'located_by': updated.get('located_by')}


@app.post('/api/cases/{cid}/report/build')
def build_report(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG 已删除')
    if not case.get('located'):
        raise HTTPException(409, '请先确认定位方向，再生成分析报告')
    r = result_for_source(case, 'effective')
    if not r:
        raise HTTPException(400, '还没有分析结果，无法生成报告')
    md = _render_report_md(case, 'effective')
    chats = [m for m in (case.get('chat') or []) if m.get('role') == 'user']
    if chats:
        md += '\n\n## 分析过程补充（AI 对话）\n'
        md += '\n'.join('- %s（%s）：%s' % (m.get('at', ''), m.get('by', ''), m.get('content', ''))
                        for m in chats[-10:])
    report = {'md': md, 'generated_at': now_str(), 'generated_by': username,
              'analysis_id': case.get('active_analysis') or ((case.get('analysis_ids') or [None])[-1]),
              'source_analysis_id': case.get('active_analysis') or ((case.get('analysis_ids') or [None])[-1])}

    def fn(c):
        c['report'] = report
        add_event(c, username, 'report_generated')
    mutate_case(cid, fn)
    audit(request, username, 'case_report_build', 'case', cid,
          {'chars': len(md), 'analysis_id': report['analysis_id']})
    return {'ok': True, 'report': report}


@app.get('/api/cases/{cid}/analyses')
def get_analyses(cid: str, request: Request):
    username = require_user(request)
    require_view(load_case(cid), username)
    return list_analyses(cid)


@app.get('/api/cases/{cid}/analyses/{aid}')
def get_analysis(cid: str, aid: str, request: Request):
    username = require_user(request)
    require_view(load_case(cid), username)
    return load_analysis(cid, aid)


@app.post('/api/cases/{cid}/cancel')
def cancel(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if not case.get('active_analysis') and case.get('status') != 'analyzing':
        raise HTTPException(400, '当前不在分析中')
    cancel_running(cid, username)
    audit(request, username, 'case_analyze_cancel', 'case', cid)
    return {'ok': True}


@app.get('/api/cases/{cid}')
def get_case(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    return case


# ---------------- manual result editing ----------------
@app.patch('/api/cases/{cid}/result')
async def edit_result(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG已删除')
    if not case.get('result'):
        raise HTTPException(400, '还没有分析结果，无法改稿')
    body = await request.json()
    fields = {}
    for k in ('conclusion', 'suspected_mechanism', 'handoff'):
        if k in body and body[k] is not None:
            fields[k] = str(body[k]).strip()
    if 'next_steps' in body:
        v = body['next_steps']
        if isinstance(v, list):
            v = '\n'.join(str(x) for x in v)
        fields['next_steps'] = str(v or '').strip()
    for k in ('conclusion', 'suspected_mechanism', 'handoff'):
        if k in fields and len(fields[k]) > 8000:
            raise HTTPException(400, '%s 超过 8000 字' % k)

    def fn(c):
        c['manual_result'] = dict(fields, edited_by=username, edited_at=now_str())
        add_event(c, username, 'result_edit')

    mutate_case(cid, fn)
    audit(request, username, 'case_result_edit', 'case', cid,
          {'fields': list(fields), 'chars': sum(len(v) for v in fields.values())})
    return {'ok': True, 'manual_result': load_case(cid).get('manual_result')}


@app.delete('/api/cases/{cid}/result/manual')
def revert_result(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if not case.get('manual_result'):
        return {'ok': True}

    def fn(c):
        c['manual_result'] = None
        add_event(c, username, 'result_revert')

    mutate_case(cid, fn)
    audit(request, username, 'case_result_revert', 'case', cid)
    return {'ok': True}


@app.get('/api/cases/{cid}/result')
def get_effective_result(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    return effective_result(case)


def _result_pick(r):
    b = r.get('boundary') or {}
    return {
        'conclusion': b.get('conclusion') or '',
        'suspected_mechanism': r.get('suspected_mechanism') or '',
        'handoff': r.get('handoff') or '',
        'next_steps': '\n'.join(r.get('next_steps') or []),
    }


@app.get('/api/cases/{cid}/result/compare')
def compare_result(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    ai = json.loads(json.dumps(case.get('result') or {}))
    eff = effective_result(case)
    manual = case.get('manual_result') or {}
    return {
        'has_manual': bool(manual),
        'manual_meta': ({'edited_by': manual.get('edited_by'), 'edited_at': manual.get('edited_at')}
                        if manual else None),
        'ai': _result_pick(ai),
        'effective': _result_pick(eff),
    }


@app.post('/api/cases/{cid}/analyses/{aid}/adopt')
def adopt_analysis_result(cid: str, aid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    rec = load_analysis(cid, aid)
    if not (rec.get('result')):
        raise HTTPException(400, '该次分析没有可用结果')

    def fn(c):
        c['result'] = rec['result']
        c['manual_result'] = None
        add_event(c, username, 'result_adopt', analysis_id=aid)

    mutate_case(cid, fn)
    audit(request, username, 'case_result_adopt', 'case', cid, {'analysis_id': aid})
    return {'ok': True, 'result': load_case(cid).get('result')}


@app.get('/api/cases/{cid}/similar')
def similar_cases(cid: str, request: Request, limit: int = 5):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    return {'items': similar.rank(dict(case, id=cid), query_cases(username), limit=limit)}


@app.post('/api/similar')
async def similar_preview(request: Request):
    username = require_user(request)
    body = await request.json()
    probe = {k: body.get(k) or '' for k in ('title', 'symptom', 'project', 'module')}
    return {'items': similar.rank(probe, query_cases(username), limit=int(body.get('limit') or 5))}


# ---------------- case links / merge ----------------
@app.post('/api/cases/{cid}/links')
async def link_case(cid: str, request: Request):
    username = require_user(request)
    body = await request.json()
    target = (body.get('target') or '').strip()
    if target == cid:
        raise HTTPException(400, '不能关联BUG自身')
    case = load_case(cid)
    require_edit(case, username)
    other = load_case(target)
    require_view(other, username)
    if case.get('merged_into') or other.get('merged_into'):
        raise HTTPException(400, '已合并的BUG不能新增关联')

    def fn_a(c):
        links = c.setdefault('links', [])
        if target not in links:
            links.append(target)
            add_event(c, username, 'link_add', target=target)

    def fn_b(c):
        links = c.setdefault('links', [])
        if cid not in links:
            links.append(cid)
            add_event(c, username, 'link_add', target=cid)

    mutate_case(cid, fn_a)
    mutate_case(target, fn_b)
    audit(request, username, 'case_link_add', 'case', cid, {'target': target})
    return {'ok': True, 'links': load_case(cid).get('links') or []}


@app.delete('/api/cases/{cid}/links/{target}')
def unlink_case(cid: str, target: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)

    def fn_a(c):
        c['links'] = [x for x in c.get('links') or [] if x != target]
        add_event(c, username, 'link_remove', target=target)

    def fn_b(c):
        c['links'] = [x for x in c.get('links') or [] if x != cid]
        add_event(c, username, 'link_remove', target=cid)

    mutate_case(cid, fn_a)
    if load_case(target):
        mutate_case(target, fn_b)
    audit(request, username, 'case_link_remove', 'case', cid, {'target': target})
    return {'ok': True}


@app.post('/api/cases/{cid}/merge')
async def merge_case(cid: str, request: Request):
    username = require_user(request)
    body = await request.json()
    target = (body.get('target') or '').strip()
    if target == cid:
        raise HTTPException(400, '不能合并BUG自身')
    master = load_case(cid)
    require_edit(master, username)
    child = load_case(target)
    require_edit(child, username)
    if master.get('merged_into'):
        raise HTTPException(400, '主BUG已被合并，不能作为合并目标')
    if child.get('merged_into'):
        raise HTTPException(400, '该BUG已被合并')
    if cid in (child.get('merged_from') or []):
        raise HTTPException(400, '存在循环合并')

    def fn_m(c):
        c.setdefault('merged_from', [])
        if target not in c['merged_from']:
            c['merged_from'].append(target)
        add_event(c, username, 'merge_in', target=target)

    def fn_c(c):
        c['merged_into'] = cid
        add_event(c, username, 'merged', master=cid)

    mutate_case(cid, fn_m)
    mutate_case(target, fn_c)
    audit(request, username, 'case_merge', 'case', cid, {'target': target})
    return {'ok': True, 'case': load_case(cid)}


@app.post('/api/cases/{cid}/unmerge')
def unmerge_case(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    master_id = case.get('merged_into')
    if not master_id:
        raise HTTPException(400, '该BUG未合并')
    if load_case(master_id):
        def fn_m(c):
            c['merged_from'] = [x for x in c.get('merged_from') or [] if x != cid]
            add_event(c, username, 'unmerge', target=cid)
        mutate_case(master_id, fn_m)

    def fn_c(c):
        c['merged_into'] = None
        add_event(c, username, 'unmerged', master=master_id)

    mutate_case(cid, fn_c)
    audit(request, username, 'case_unmerge', 'case', cid, {'master': master_id})
    return {'ok': True}


@app.get('/api/cases/{cid}/evidence')
def get_evidence(cid: str, request: Request):
    username = require_user(request)
    require_view(load_case(cid), username)
    p = os.path.join(case_dir(cid), 'txt', 'evidence.txt')
    if not os.path.exists(p):
        raise HTTPException(404, 'no evidence')
    return PlainTextResponse(open(p, encoding='utf-8', errors='replace').read())


# ---------------- reports ----------------
def _render_report_md(case, source='effective'):
    r = result_for_source(case, source)
    manual = r.get('_manual')
    if source != 'ai' and r.get('report_md') and not manual:
        return r['report_md']
    b = r.get('boundary') or {}
    source = ('人工改稿（%s @ %s）' % (manual.get('edited_by') or '-', manual.get('edited_at') or '-')
              if manual else 'AI 草稿')
    lines = ['# 测试问题分析报告：%s' % case.get('title', ''), '',
             '- 时间：%s（%s）' % (case.get('event_time', ''), case.get('time_type', 'pc')),
             '- 项目/模块：%s / %s' % (case.get('project', '-'), case.get('module', '-')),
             '- 版本：%s' % case.get('version_text', case.get('version', '-')),
             '- 分级：%s' % case.get('grade', 'P1'),
             '- 状态：%s' % STATUS_LABELS.get(case.get('status'), case.get('status')),
             '- 结果来源：%s' % source, '',
             '## 结论',
             '%s（层：%s，侧：%s，置信度：%s）' % (b.get('conclusion') or r.get('summary', ''),
                                              b.get('layer', '-'), b.get('side', '-'), b.get('confidence', '-')),
             '', '## 分层定界']
    for x in r.get('layers') or []:
        lines.append('- %s：%s —— %s' % (x.get('layer', ''), x.get('verdict', ''), x.get('evidence', '')))
    lines += ['', '## 测试已确认']
    for x in r.get('confirmed_by_test') or []:
        lines.append('- ' + x)
    lines += ['', '## 疑似机制（待开发确认）', r.get('suspected_mechanism', ''), '', '## 待确认项']
    for x in r.get('pending') or []:
        lines.append('- %s（%s）：%s' % (x.get('item', ''), x.get('owner', ''), x.get('how', '')))
    lines += ['', '## 下一步']
    for x in r.get('next_steps') or []:
        lines.append('- ' + x)
    lines += ['', '## 交接单', r.get('handoff', '')]
    return '\n'.join(lines)


def _effective_report_md(case):
    """Stored report (with chat supplements / manual edits) wins for effective source."""
    report = case.get('report') or {}
    if report.get('md'):
        return report['md']
    return _render_report_md(case, 'effective')


@app.get('/api/cases/{cid}/report')
def get_report(cid: str, request: Request, source: str = 'effective'):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    md = _render_report_md(case, source) if source == 'ai' else _effective_report_md(case)
    return PlainTextResponse(md, media_type='text/markdown; charset=utf-8',
                             headers={'Content-Disposition': 'attachment; filename="report.md"'})


@app.patch('/api/cases/{cid}/report')
async def edit_report(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    require_edit(case, username)
    if case.get('deleted_at'):
        raise HTTPException(400, 'BUG 已删除')
    if not case.get('located'):
        raise HTTPException(409, '请先确认定位方向，再编辑报告')
    report = case.get('report') or {}
    if not report.get('md'):
        raise HTTPException(409, '请先生成报告，再编辑')
    try:
        body = await request.json()
    except Exception:
        body = {}
    md = str((body or {}).get('md') or '')
    if not md.strip():
        raise HTTPException(400, '报告内容不能为空')
    if len(md) > 200000:
        raise HTTPException(400, '报告内容过长（上限 200000 字符）')
    base = (body or {}).get('base_generated_at')

    def fn(c):
        cur = c.get('report') or {}
        if not cur.get('md'):
            raise HTTPException(409, '报告已被清除，请重新生成')
        if base and str(base) != str(cur.get('generated_at') or ''):
            raise HTTPException(409, '报告已被重新生成，请刷新后再编辑')
        cur['md'] = md
        cur['edited_at'] = now_str()
        cur['edited_by'] = username
        c['report'] = cur
        add_event(c, username, 'report_edited', chars=len(md))
    updated = mutate_case(cid, fn)
    audit(request, username, 'case_report_edit', 'case', cid,
          {'chars': len(md), 'edited_at': (updated.get('report') or {}).get('edited_at')})
    return {'ok': True, 'report': updated.get('report')}


@app.get('/api/cases/{cid}/report.xlsx')
def get_report_xlsx(cid: str, request: Request, source: str = 'effective'):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    r = result_for_source(case, source)
    six = pipeline.make_six_fields(case, r)
    jp = os.path.join(case_dir(cid), 'txt', 'case.json')
    save_json(jp, {'sheet': '工作中印象深刻的问题', 'cases': [six]})
    out_dir = os.path.join(case_dir(cid), 'out')
    os.makedirs(out_dir, exist_ok=True)
    xlsx = os.path.join(out_dir, '六字段总结.xlsx')
    code, logtext = pipeline.run_script(user_settings(username), ['make_case_xlsx.py', '--out', xlsx, '--json', jp], timeout=120)
    if code != 0 or not os.path.exists(xlsx):
        raise HTTPException(500, '生成 xlsx 失败：%s' % logtext[:300])
    return FileResponse(xlsx, filename='six-fields.xlsx')


DEFECT_HEADERS = ['标题', '项目', '模块', '设备版本', '问题时间', '时间口径', '分级', '状态',
                  '现象描述', '定界结论', '定界层', '归属方', '置信度', '分层定界',
                  '疑似机制（待开发确认）', '待确认项', '关联BUG', '合并状态', '附件清单', 'BUGID']


def defect_row(case, source='effective'):
    r = result_for_source(case, source)
    b = r.get('boundary') or {}
    layers = '；'.join('%s：%s' % (x.get('layer') or '', x.get('verdict') or '')
                      for x in r.get('layers') or [])
    pending = '；'.join(str(x.get('item') or '') for x in r.get('pending') or [])
    if case.get('merged_into'):
        merge = '已合并到 %s' % case['merged_into']
    elif case.get('merged_from'):
        merge = '含 %d 个合并BUG' % len(case['merged_from'])
    else:
        merge = '无'
    return [case.get('title') or '', case.get('project') or '', case.get('module') or '',
            case.get('version_text') or '', case.get('event_time') or '',
            '设备时间' if case.get('time_type') == 'device' else 'PC时间',
            case.get('grade') or '', STATUS_LABELS.get(case.get('status'), case.get('status') or ''),
            case.get('symptom') or '', b.get('conclusion') or r.get('summary') or '',
            b.get('layer') or '', b.get('side') or '', b.get('confidence') or '',
            layers, r.get('suspected_mechanism') or '', pending,
            ','.join(case.get('links') or []), merge,
            '；'.join(x['name'] for x in case.get('files') or []), case.get('id') or '']


def _defect_csv_bytes(rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(DEFECT_HEADERS)
    writer.writerows(rows)
    return ('\ufeff' + buf.getvalue()).encode('utf-8')


def _defect_csv_response(rows, filename):
    return Response(content=_defect_csv_bytes(rows), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename="%s"' % filename})


@app.get('/api/cases/{cid}/defect.csv')
def export_defect(cid: str, request: Request, source: str = 'effective'):
    username = require_user(request)
    case = load_case(cid)
    require_view(case, username)
    audit(request, username, 'case_export_defect', 'case', cid, {'source': source})
    return _defect_csv_response([defect_row(case, source)], 'defect-%s.csv' % cid)


@app.get('/api/batch/defect.csv')
def export_defect_batch(request: Request, ids: str = '', source: str = 'effective'):
    username = require_user(request)
    id_list = [x.strip() for x in (ids or '').split(',') if x.strip()][:100]
    if not id_list:
        raise HTTPException(400, '没有选择BUG')
    rows, skipped = [], []
    for cid in id_list:
        try:
            case = load_case(cid)
        except HTTPException:
            skipped.append(cid)
            continue
        if not can_view_case(case, username):
            skipped.append(cid)
            continue
        rows.append(defect_row(case, source))
    audit(request, username, 'case_defect_batch_export', 'batch', None,
          {'requested': len(id_list), 'exported': len(rows), 'skipped': len(skipped), 'source': source})
    return _defect_csv_response(rows, 'defects-batch.csv')


@app.get('/api/batch/reports.zip')
def export_batch_reports(request: Request, ids: str = '', source: str = 'effective'):
    username = require_user(request)
    id_list = [x.strip() for x in (ids or '').split(',') if x.strip()][:100]
    if not id_list:
        raise HTTPException(400, '没有选择BUG')
    source = 'ai' if source == 'ai' else 'effective'
    items, skipped = [], []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for cid in id_list:
            try:
                case = load_case(cid)
            except HTTPException:
                skipped.append({'id': cid, 'reason': 'BUG不存在'})
                continue
            if not can_view_case(case, username):
                skipped.append({'id': cid, 'reason': '无权限'})
                continue
            z.writestr('reports/%s-report.md' % cid,
                       _effective_report_md(case) if source != 'ai' else _render_report_md(case, 'ai'))
            z.writestr('defects/%s-defect.csv' % cid, _defect_csv_bytes([defect_row(case, source)]))
            items.append({'id': cid, 'title': case.get('title') or '',
                          'status': case.get('status'), 'grade': case.get('grade'),
                          'manual_edited': bool(case.get('manual_result'))})
        manifest = {
            'generated_at': now_str(), 'source': source,
            'count': len(items), 'items': items, 'skipped': skipped,
            'note': 'reports/ 为 Markdown 报告，defects/ 为缺陷单 CSV；source=ai 表示 AI 原稿，effective 表示人工定稿（如有）。',
        }
        z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
    data = buf.getvalue()
    audit(request, username, 'case_report_batch_export', 'batch', None,
          {'requested': len(id_list), 'exported': len(items), 'skipped': len(skipped),
           'source': source, 'size': len(data)})
    fname = 'triage-reports-%s.zip' % datetime.now().strftime('%Y%m%d-%H%M%S')
    return Response(content=data, media_type='application/zip',
                    headers={'Content-Disposition': 'attachment; filename="%s"' % fname})


@app.post('/api/batch/assign')
async def batch_assign(request: Request):
    username = require_user(request)
    body = await request.json()
    ids = [str(x) for x in (body.get('ids') or [])][:100]
    target = (body.get('assignee') or '').strip()
    if not ids:
        raise HTTPException(400, '没有选择BUG')
    if target not in load_users():
        raise HTTPException(400, '指派用户不存在')
    results = []
    for cid in ids:
        try:
            case = load_case(cid)
            require_edit(case, username)
            if case.get('deleted_at'):
                raise HTTPException(400, 'BUG已删除')
            if case.get('status') == 'analyzing':
                raise HTTPException(409, '分析中不能指派')

            def fn(c):
                old = c.get('assignee')
                c['assignee'] = target
                add_event(c, username, 'assign', assignee=target, previous=old)

            mutate_case(cid, fn)
            if target != username:
                push_user_notification(target, 'assign', '你被指派了BUG：%s' % (case.get('title') or cid),
                                       '来自 %s（批量）' % username, cid)
            audit(request, username, 'case_assign', 'case', cid, {'assignee': target, 'batch': True})
            results.append({'id': cid, 'ok': True})
        except HTTPException as e:
            results.append({'id': cid, 'ok': False, 'error': e.detail})
        except Exception as e:
            results.append({'id': cid, 'ok': False, 'error': str(e)[:200]})
    audit(request, username, 'case_batch_assign', 'batch', None,
          {'count': len(ids), 'assignee': target, 'ok': sum(1 for r in results if r['ok'])})
    return {'results': results, 'ok': sum(1 for r in results if r['ok'])}


@app.post('/api/batch/status')
async def batch_status(request: Request):
    username = require_user(request)
    body = await request.json()
    ids = [str(x) for x in (body.get('ids') or [])][:100]
    target = body.get('status')
    reason = (body.get('reason') or '').strip()
    if not ids:
        raise HTTPException(400, '没有选择BUG')
    if target not in MANUAL_TARGETS:
        raise HTTPException(400, '不允许批量设置为 %s' % target)
    results = []
    for cid in ids:
        try:
            case = load_case(cid)
            require_edit(case, username)
            if case.get('deleted_at'):
                raise HTTPException(400, 'BUG已删除')
            cur = case.get('status')
            if cur == 'analyzing':
                raise HTTPException(409, '分析中不能变更状态')
            if target not in TRANSITIONS.get(cur, []):
                raise HTTPException(400, '不允许从「%s」变更为「%s」' % (
                    STATUS_LABELS.get(cur, cur), STATUS_LABELS.get(target, target)))

            def fn(c):
                c['status'] = target
                c.setdefault('status_history', []).append(
                    {'from': cur, 'to': target, 'by': username, 'at': now_str(), 'reason': reason})
                add_event(c, username, 'status', **{'from': cur, 'to': target, 'reason': reason})

            updated = mutate_case(cid, fn)
            audit(request, username, 'case_status', 'case', cid,
                  {'from': cur, 'to': target, 'batch': True})
            notify_case_status(updated, username, cur, target)
            results.append({'id': cid, 'ok': True})
        except HTTPException as e:
            results.append({'id': cid, 'ok': False, 'error': e.detail})
        except Exception as e:
            results.append({'id': cid, 'ok': False, 'error': str(e)[:200]})
    audit(request, username, 'case_batch_status', 'batch', None,
          {'count': len(ids), 'status': target, 'ok': sum(1 for r in results if r['ok'])})
    return {'results': results, 'ok': sum(1 for r in results if r['ok'])}


# ---------------- startup recovery ----------------
@app.on_event('startup')
def recover_stale_jobs():
    repo.init()
    try:
        mig = repo.migrate_from_json(CASES_DIR, USERS_PATH)
        if mig.get('migrated'):
            print('[storage] migrated JSON -> sqlite:', mig)
    except Exception as e:
        print('[storage] migration error:', e)
    try:
        repo.purge_sessions()
    except Exception:
        pass
    for cid in repo.case_ids():
        try:
            c = load_case(cid)
        except HTTPException:
            continue
        if c.get('status') == 'analyzing' and not c.get('deleted_at'):
            def fn(c2):
                c2['status'] = 'error'
                c2['error'] = '服务重启，分析已中断，请重试'
                c2['active_analysis'] = None
                add_event(c2, 'system', 'analyze_interrupted')
            try:
                mutate_case(cid, fn)
            except HTTPException:
                pass
        elif c.get('active_analysis'):
            def clear_active(c2):
                c2['active_analysis'] = None
                add_event(c2, 'system', 'analyze_interrupted')
            try:
                mutate_case(cid, clear_active)
            except HTTPException:
                pass
        try:
            finish_running_analyses(cid, 'error', '服务重启，分析中断')
        except Exception:
            pass


@app.get('/')
def index():
    return FileResponse(os.path.join(STATIC, 'index.html'))


@app.get('/api/health')
def health():
    try:
        counts = repo.counts()
    except Exception:
        counts = {}
    return {'ok': True, 'version': config.app_version(), 'storage': 'sqlite',
            'providers': len(ai.PROVIDERS), 'counts': counts,
            'analyze_concurrency': ANALYZE_CONCURRENCY,
            'dingtalk': {'configured': dingtalk.public_config()['configured'],
                         'enabled': dingtalk.public_config()['enabled']},
            'notify': {'enabled': notify.public_config()['enabled']},
            'knowledge': counts.get('knowledge', 0)}


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8765)
