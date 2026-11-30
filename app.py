#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local web app for the vehicle-log-triage skill: multi-provider AI, per-user settings, case library."""
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
from datetime import datetime

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

import ai
import pipeline

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, 'static')
DATA = os.path.join(BASE, 'data')
CASES_DIR = os.path.join(DATA, 'cases')
USERS_PATH = os.path.join(DATA, 'users.json')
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

SESSIONS = {}  # token -> username (in-memory; restart = re-login)
SESSION_DAYS = 7

app = FastAPI(title='车载日志问题定位控制台')
app.mount('/static', StaticFiles(directory=STATIC), name='static')


# ---------------- storage helpers ----------------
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
    return load_json(USERS_PATH, {})


def save_users(users):
    save_json(USERS_PATH, users)


def hash_pw(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 120000).hex()


def public_user(username, user):
    s = dict(DEFAULT_SETTINGS)
    s.update(user.get('settings') or {})
    return {
        'username': username,
        'provider': s['provider'],
        'model': s['model'],
        'base_url': s['base_url'],
        'skill_dir': s['skill_dir'],
        'mock': bool(s['mock']),
        'has_key': bool(s['api_key']),
        'api_key_masked': ('%s****%s' % (s['api_key'][:6], s['api_key'][-4:])) if s.get('api_key') else '',
    }


def set_session(response, username):
    token = secrets.token_urlsafe(24)
    SESSIONS[token] = username
    response.set_cookie('sid', token, max_age=SESSION_DAYS * 86400, httponly=True, samesite='lax')
    return response


def current_user(request: Request):
    token = request.cookies.get('sid')
    return SESSIONS.get(token) if token else None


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


def case_dir(cid):
    return os.path.join(CASES_DIR, cid)


def load_case(cid):
    p = os.path.join(case_dir(cid), 'case.json')
    if not os.path.exists(p):
        raise HTTPException(404, '案件不存在')
    return load_json(p, {})


def save_case(case):
    save_json(os.path.join(case_dir(case['id']), 'case.json'), case)


def kind_of(name):
    ext = os.path.splitext(name)[1].lower()
    if ext == '.rtf':
        return 'rtf'
    if ext in ('.log', '.txt'):
        return 'log'
    if ext in ('.pcap', '.pcapng', '.cap'):
        return 'pcap'
    return 'other'


# ---------------- auth ----------------
@app.post('/api/auth/register')
async def register(req: Request):
    body = await req.json()
    username = (body.get('username') or '').strip()
    password = body.get('password') or ''
    if not re.fullmatch(r'[a-zA-Z0-9_\u4e00-\u9fa5]{2,20}', username):
        raise HTTPException(400, '用户名需 2~20 位（字母/数字/下划线/中文）')
    if len(password) < 4:
        raise HTTPException(400, '密码至少 4 位')
    users = load_users()
    if username in users:
        raise HTTPException(400, '用户名已存在')
    salt = secrets.token_hex(8)
    users[username] = {
        'salt': salt,
        'password': hash_pw(password, salt),
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'settings': dict(DEFAULT_SETTINGS),
    }
    save_users(users)
    from fastapi.responses import JSONResponse
    resp = JSONResponse({'ok': True, 'username': username})
    return set_session(resp, username)


@app.post('/api/auth/login')
async def login(req: Request):
    body = await req.json()
    username = (body.get('username') or '').strip()
    password = body.get('password') or ''
    users = load_users()
    u = users.get(username)
    if not u or hash_pw(password, u.get('salt', '00')) != u.get('password'):
        raise HTTPException(401, '用户名或密码错误')
    from fastapi.responses import JSONResponse
    resp = JSONResponse({'ok': True, 'username': username})
    return set_session(resp, username)


@app.post('/api/auth/logout')
async def logout(req: Request):
    token = req.cookies.get('sid')
    SESSIONS.pop(token, None)
    from fastapi.responses import JSONResponse
    resp = JSONResponse({'ok': True})
    resp.delete_cookie('sid')
    return resp


# ---------------- profile & provider ----------------
@app.get('/api/me')
def me(request: Request):
    username = require_user(request)
    users = load_users()
    return public_user(username, users.get(username, {}))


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
    return {'ok': True}


@app.get('/api/providers')
def providers():
    out = []
    for pid, p in ai.PROVIDERS.items():
        out.append({
            'id': pid, 'label': p['label'], 'base_url': p['base_url'], 'kind': p['kind'],
            'models': p['models'], 'note': p['note'], 'key_hint': p['key_hint'], 'docs': p['docs'],
        })
    return out


@app.post('/api/me/models')
async def models(request: Request):
    """Try the provider's real /models endpoint; fall back to the reference list."""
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


# ---------------- cases ----------------
def case_brief(c):
    u = c.get('usage') or {}
    return {
        'id': c.get('id'), 'title': c.get('title'), 'event_time': c.get('event_time'),
        'time_type': c.get('time_type'), 'project': c.get('project'), 'module': c.get('module'),
        'grade': c.get('grade'), 'status': c.get('status'), 'output_mode': c.get('output_mode'),
        'owner': c.get('owner'), 'created_at': c.get('created_at'),
        'tokens_in': u.get('prompt_tokens', 0), 'tokens_out': u.get('completion_tokens', 0),
        'summary': ((c.get('result') or {}).get('boundary') or {}).get('conclusion')
                   or (c.get('result') or {}).get('summary', ''),
    }


@app.get('/api/cases')
def list_cases(request: Request, q: str = '', project: str = '', module: str = '',
               status: str = '', grade: str = '', mine: int = 0):
    username = require_user(request)
    items = []
    for cid in os.listdir(CASES_DIR):
        p = os.path.join(CASES_DIR, cid, 'case.json')
        if not os.path.exists(p):
            continue
        try:
            c = load_json(p, {})
        except Exception:
            continue
        if not c:
            continue
        if mine and c.get('owner') != username:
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
            hay = ' '.join(str(c.get(k) or '') for k in ('title', 'symptom', 'project', 'module', 'id', 'owner')).lower()
            if ql not in hay:
                continue
        items.append(case_brief(c))
    items.sort(key=lambda x: x.get('created_at') or '', reverse=True)
    return items


@app.get('/api/cases/facets')
def facets(request: Request):
    require_user(request)
    projects, modules, statuses = set(), set(), set()
    for cid in os.listdir(CASES_DIR):
        p = os.path.join(CASES_DIR, cid, 'case.json')
        if not os.path.exists(p):
            continue
        c = load_json(p, {})
        if c.get('project'):
            projects.add(c['project'])
        if c.get('module'):
            modules.add(c['module'])
        if c.get('status'):
            statuses.add(c['status'])
    return {'projects': sorted(projects), 'modules': sorted(modules), 'statuses': sorted(statuses)}


@app.get('/api/cases/export.xlsx')
def export_cases(request: Request, q: str = '', project: str = '', module: str = '',
                 status: str = '', grade: str = '', mine: int = 0):
    require_user(request)
    rows = list_cases(request, q=q, project=project, module=module, status=status, grade=grade, mine=mine)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    wb = Workbook()
    ws = wb.active
    ws.title = '问题案件'
    headers = ['案件ID', '标题', '项目', '模块', '问题时间', '时间口径', '分级', '状态',
               '负责人', '创建时间', '输入tokens', '输出tokens', '结论/定界']
    ws.append(headers)
    thin = Side(style='thin', color='C9C9C9')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for c in range(1, len(headers) + 1):
        cell = ws.cell(1, c)
        cell.font = Font(name='微软雅黑', size=10.5, bold=True, color='7F0000')
        cell.fill = PatternFill('solid', fgColor='FBE5E5')
        cell.alignment = Alignment(wrap_text=True, vertical='center', horizontal='center')
        cell.border = border
    for r in rows:
        ws.append([r['id'], r['title'], r.get('project') or '', r.get('module') or '',
                   r.get('event_time') or '', '设备时间' if r.get('time_type') == 'device' else 'PC时间',
                   r.get('grade') or '', r.get('status') or '', r.get('owner') or '',
                   r.get('created_at') or '', r.get('tokens_in') or 0, r.get('tokens_out') or 0,
                   (r.get('summary') or '')[:300]])
    widths = [30, 30, 14, 14, 20, 10, 8, 12, 10, 20, 10, 10, 60]
    from openpyxl.utils import get_column_letter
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
    return FileResponse(out, filename='cases-export.xlsx')


@app.post('/api/cases')
async def create_case(request: Request):
    username = require_user(request)
    body = await request.json()
    if not body.get('title'):
        raise HTTPException(400, 'title required')
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    slug = re.sub(r'[^a-zA-Z0-9]+', '-', body.get('title', ''))[:24].strip('-').lower()
    cid = stamp + ('-' + slug if slug else '')
    os.makedirs(os.path.join(CASES_DIR, cid, 'raw'), exist_ok=True)
    os.makedirs(os.path.join(CASES_DIR, cid, 'txt'), exist_ok=True)
    case = {
        'id': cid,
        'title': (body.get('title') or '').strip(),
        'event_time': (body.get('event_time') or '').strip(),
        'time_type': body.get('time_type') or 'pc',
        'project': (body.get('project') or '').strip(),
        'module': (body.get('module') or '').strip(),
        'version': (body.get('version') or '').strip(),
        'symptom': (body.get('symptom') or '').strip(),
        'grade': body.get('grade') or 'P1',
        'output_mode': body.get('output_mode') or 'lite',
        'owner': username,
        'files': [],
        'status': 'created',
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'logs': [],
        'result': None,
        'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'calls': 0},
    }
    save_case(case)
    return case


@app.post('/api/cases/{cid}/upload')
async def upload(cid: str, req: Request, name: str):
    require_user(req)
    case = load_case(cid)
    if not name or '/' in name or '\\' in name:
        raise HTTPException(400, 'bad file name')
    data = await req.body()
    if not data:
        raise HTTPException(400, 'empty file')
    with open(os.path.join(case_dir(cid), 'raw', name), 'wb') as f:
        f.write(data)
    case['files'] = [x for x in case['files'] if x['name'] != name]
    case['files'].append({'name': name, 'size': len(data), 'kind': kind_of(name)})
    save_case(case)
    return {'ok': True, 'files': case['files']}


@app.post('/api/cases/{cid}/preprocess')
def preprocess(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    case['status'] = 'preprocessing'
    save_case(case)
    try:
        info = pipeline.preprocess(case, user_settings(username), case_dir(cid))
        case['preprocess'] = info
        case['status'] = 'preprocessed'
        case['logs'].append(pipeline.log('预处理完成：窗口 %s，证据 %d 字符' % (info.get('window'), info.get('evidence_chars', 0))))
        save_case(case)
        return {'ok': True, 'preprocess': info}
    except Exception as e:
        case['status'] = 'error'
        case['error'] = str(e)
        case['logs'].append(pipeline.log('预处理失败：%s' % e))
        save_case(case)
        raise HTTPException(500, str(e))


def _watchdog(cid, started):
    while True:
        time.sleep(5)
        try:
            c = load_case(cid)
        except Exception:
            return
        if c.get('status') != 'analyzing':
            return
        if time.time() - started > pipeline.ANALYZE_TIMEOUT_SEC:
            c['status'] = 'error'
            c['error'] = '分析超时（>%d 秒），已自动停止；可重试或换更快的模型' % pipeline.ANALYZE_TIMEOUT_SEC
            c['logs'].append(pipeline.log(c['error']))
            save_case(c)
            return


def _analyze_worker(cid, settings):
    try:
        case = load_case(cid)
        if settings.get('mock'):
            ev = open(os.path.join(case_dir(cid), 'txt', 'evidence.txt'), encoding='utf-8', errors='replace').read()
            result, usage = pipeline.mock_result(case, ev, case_dir(cid)), {'prompt_tokens': 0, 'completion_tokens': 0}
        else:
            result, usage, _ = pipeline.analyze(case, settings, case_dir(cid))
        case = load_case(cid)
        if case.get('status') != 'analyzing':
            return  # cancelled / timed out
        case['result'] = result
        u = case.get('usage') or {}
        case['usage'] = {
            'prompt_tokens': u.get('prompt_tokens', 0) + usage.get('prompt_tokens', 0),
            'completion_tokens': u.get('completion_tokens', 0) + usage.get('completion_tokens', 0),
            'calls': u.get('calls', 0) + 1,
        }
        case['status'] = 'done'
        case['logs'].append(pipeline.log('AI 分析完成：输入 %s tokens，输出 %s tokens' % (
            usage.get('prompt_tokens'), usage.get('completion_tokens'))))
        save_case(case)
    except Exception as e:
        try:
            c = load_case(cid)
            if c.get('status') == 'analyzing':
                c['status'] = 'error'
                c['error'] = str(e)
                c['logs'].append(pipeline.log('AI 分析失败：%s' % e))
                save_case(c)
        except Exception:
            pass


@app.post('/api/cases/{cid}/analyze')
async def analyze(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    try:
        body = await request.json()
    except Exception:
        body = {}
    mode = body.get('output_mode') if isinstance(body, dict) else None
    if mode in ('lite', 'full'):
        case['output_mode'] = mode
    if not case.get('files'):
        raise HTTPException(400, '请先上传日志文件')
    settings = user_settings(username)
    if not settings.get('api_key') and settings.get('provider') != 'ollama' and not settings.get('mock'):
        raise HTTPException(400, '未配置模型 API Key，请先到「设置」填写')
    if case['status'] == 'analyzing':
        raise HTTPException(409, '正在分析中')
    case['status'] = 'analyzing'
    case['error'] = None
    case['logs'].append(pipeline.log('开始 AI 分析（%s，模型 %s/%s）' % (
        '完整报告' if case.get('output_mode') == 'full' else '轻量', settings.get('provider'), settings.get('model'))))
    save_case(case)
    started = time.time()
    threading.Thread(target=_analyze_worker, args=(cid, dict(settings)), daemon=True).start()
    threading.Thread(target=_watchdog, args=(cid, started), daemon=True).start()
    return {'ok': True, 'status': 'analyzing'}


@app.post('/api/cases/{cid}/cancel')
def cancel(cid: str, request: Request):
    require_user(request)
    case = load_case(cid)
    if case.get('status') != 'analyzing':
        raise HTTPException(400, '当前不在分析中')
    case['status'] = 'cancelled'
    case['logs'].append(pipeline.log('用户取消分析'))
    save_case(case)
    return {'ok': True}


@app.get('/api/cases/{cid}')
def get_case(cid: str, request: Request):
    require_user(request)
    return load_case(cid)


@app.get('/api/cases/{cid}/evidence')
def get_evidence(cid: str, request: Request):
    require_user(request)
    p = os.path.join(case_dir(cid), 'txt', 'evidence.txt')
    if not os.path.exists(p):
        raise HTTPException(404, 'no evidence')
    return PlainTextResponse(open(p, encoding='utf-8', errors='replace').read())


def _render_report_md(case):
    r = case.get('result') or {}
    if r.get('report_md'):
        return r['report_md']
    b = r.get('boundary') or {}
    lines = ['# 测试问题分析报告：%s' % case.get('title', ''), '',
             '- 时间：%s（%s）' % (case.get('event_time', ''), case.get('time_type', 'pc')),
             '- 项目/模块：%s / %s' % (case.get('project', '-'), case.get('module', '-')),
             '- 版本：%s' % case.get('version', '-'),
             '- 分级：%s' % case.get('grade', 'P1'), '',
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


@app.get('/api/cases/{cid}/report')
def get_report(cid: str, request: Request):
    require_user(request)
    case = load_case(cid)
    return PlainTextResponse(_render_report_md(case), media_type='text/markdown; charset=utf-8',
                             headers={'Content-Disposition': 'attachment; filename="report.md"'})


@app.get('/api/cases/{cid}/report.xlsx')
def get_report_xlsx(cid: str, request: Request):
    username = require_user(request)
    case = load_case(cid)
    r = case.get('result') or {}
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


@app.get('/')
def index():
    return FileResponse(os.path.join(STATIC, 'index.html'))


@app.get('/api/health')
def health():
    return {'ok': True, 'providers': len(ai.PROVIDERS)}


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='127.0.0.1', port=8765)
