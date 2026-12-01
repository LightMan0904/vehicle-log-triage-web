#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lightweight SQLite repository (stdlib only) for the triage console.

Design: one JSON document per row (`data` column) + a few indexed columns for
future SQL-side filtering. Raw logs stay on the filesystem; the DB only stores
metadata (cases/users/analyses/sessions). No external services required.

Env:
    TRIAGE_DATA_DIR   data directory (default: <app>/data)
    TRIAGE_DB         override DB file path
"""
import json
import os
import sqlite3
import threading
import time

from triage import config

APP_DIR = config.ROOT
DATA_DIR = config.DATA_DIR
DB_PATH = config.DB_PATH
CASES_DIR = config.CASES_DIR
USERS_PATH = config.USERS_PATH

_lock = threading.Lock()


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('PRAGMA busy_timeout=30000')
    con.row_factory = sqlite3.Row
    return con


def backup_to(path):
    """Consistent online backup of the SQLite DB to `path` (stdlib backup API)."""
    src = _conn()
    try:
        dst = sqlite3.connect(path)
        try:
            with dst:
                src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def init():
    with _conn() as con:
        con.executescript('''        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            data     TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cases (
            id          TEXT PRIMARY KEY,
            data        TEXT NOT NULL,
            project     TEXT,
            module      TEXT,
            status      TEXT,
            grade       TEXT,
            owner       TEXT,
            assignee    TEXT,
            deleted_at  TEXT,
            created_at  TEXT,
            updated_at  TEXT,
            version     INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_cases_status   ON cases(status);
        CREATE INDEX IF NOT EXISTS idx_cases_project  ON cases(project, module);
        CREATE INDEX IF NOT EXISTS idx_cases_updated  ON cases(updated_at);
        CREATE TABLE IF NOT EXISTS analyses (
            id         TEXT PRIMARY KEY,
            case_id    TEXT NOT NULL,
            data       TEXT NOT NULL,
            started_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_analyses_case ON analyses(case_id, started_at);
        CREATE TABLE IF NOT EXISTS sessions (
            token      TEXT PRIMARY KEY,
            username   TEXT NOT NULL,
            expires_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS audit_logs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            actor       TEXT,
            action      TEXT,
            target_type TEXT,
            target_id   TEXT,
            detail      TEXT,
            ip          TEXT,
            created_at  TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);
        CREATE INDEX IF NOT EXISTS idx_audit_actor   ON audit_logs(actor);
        CREATE TABLE IF NOT EXISTS project_members (
            project  TEXT NOT NULL,
            username TEXT NOT NULL,
            PRIMARY KEY (project, username)
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            username   TEXT NOT NULL,
            type       TEXT,
            title      TEXT,
            body       TEXT,
            case_id    TEXT,
            read       INTEGER DEFAULT 0,
            created_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(username, read, id);
        CREATE TABLE IF NOT EXISTS knowledge_docs (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            project    TEXT,
            title      TEXT NOT NULL,
            doc_type   TEXT,
            content    TEXT,
            created_by TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_knowledge_project ON knowledge_docs(project);
        ''')


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False)


def _load(text):
    try:
        return json.loads(text)
    except Exception:
        return {}


# ---------------- meta key/value ----------------
def get_meta(key, default=None):
    with _conn() as con:
        row = con.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return _load(row['value']) if row else default


def set_meta(key, value):
    with _lock, _conn() as con:
        con.execute('INSERT INTO meta(key, value) VALUES(?, ?) '
                    'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                    (key, _dump(value)))


# ---------------- users ----------------
def load_users():
    with _conn() as con:
        return {r['username']: _load(r['data']) for r in con.execute('SELECT username, data FROM users')}


def save_users(users):
    with _lock, _conn() as con:
        existing = {r[0] for r in con.execute('SELECT username FROM users')}
        for name, data in users.items():
            con.execute('INSERT INTO users(username, data) VALUES(?, ?) '
                        'ON CONFLICT(username) DO UPDATE SET data=excluded.data',
                        (name, _dump(data)))
        for name in existing - set(users):
            con.execute('DELETE FROM users WHERE username=?', (name,))


def get_user(username):
    with _conn() as con:
        row = con.execute('SELECT data FROM users WHERE username=?', (username,)).fetchone()
        return _load(row['data']) if row else None


# ---------------- cases ----------------
def _case_row(case):
    return (
        case.get('id'), _dump(case), case.get('project'), case.get('module'),
        case.get('status'), case.get('grade'), case.get('owner'), case.get('assignee'),
        case.get('deleted_at'), case.get('created_at'), case.get('updated_at'),
        int(case.get('version') or 1),
    )


def put_case(case):
    with _lock, _conn() as con:
        con.execute('''
            INSERT INTO cases(id, data, project, module, status, grade, owner, assignee,
                              deleted_at, created_at, updated_at, version)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                data=excluded.data, project=excluded.project, module=excluded.module,
                status=excluded.status, grade=excluded.grade, owner=excluded.owner,
                assignee=excluded.assignee, deleted_at=excluded.deleted_at,
                created_at=excluded.created_at, updated_at=excluded.updated_at,
                version=excluded.version
        ''', _case_row(case))


def get_case(cid):
    with _conn() as con:
        row = con.execute('SELECT data FROM cases WHERE id=?', (cid,)).fetchone()
        return _load(row['data']) if row else None


def delete_case(cid):
    with _lock, _conn() as con:
        con.execute('DELETE FROM cases WHERE id=?', (cid,))
        con.execute('DELETE FROM analyses WHERE case_id=?', (cid,))


def all_cases():
    with _conn() as con:
        return [_load(r['data']) for r in con.execute('SELECT data FROM cases')]


def case_ids():
    with _conn() as con:
        return [r[0] for r in con.execute('SELECT id FROM cases')]


def counts():
    with _conn() as con:
        return {
            'users': con.execute('SELECT COUNT(*) FROM users').fetchone()[0],
            'cases': con.execute('SELECT COUNT(*) FROM cases').fetchone()[0],
            'analyses': con.execute('SELECT COUNT(*) FROM analyses').fetchone()[0],
            'sessions': con.execute('SELECT COUNT(*) FROM sessions').fetchone()[0],
            'audit': con.execute('SELECT COUNT(*) FROM audit_logs').fetchone()[0],
            'knowledge': con.execute('SELECT COUNT(*) FROM knowledge_docs').fetchone()[0],
        }


# ---------------- audit ----------------
def add_audit(actor, action, target_type=None, target_id=None, detail=None, ip=None):
    with _lock, _conn() as con:
        con.execute('INSERT INTO audit_logs(actor, action, target_type, target_id, detail, ip, created_at) '
                    'VALUES(?, ?, ?, ?, ?, ?, ?)',
                    (actor, action, target_type, target_id, detail, ip, _now()))


def list_audit(limit=100, actor=None, action=None):
    sql = 'SELECT * FROM audit_logs WHERE 1=1'
    args = []
    if actor:
        sql += ' AND actor=?'
        args.append(actor)
    if action:
        sql += ' AND action LIKE ?'
        args.append('%' + action + '%')
    sql += ' ORDER BY id DESC LIMIT ?'
    args.append(max(1, min(500, int(limit))))
    with _conn() as con:
        return [dict(r) for r in con.execute(sql, args)]


# ---------------- project members ----------------
def projects_of(username):
    with _conn() as con:
        return {r[0] for r in con.execute('SELECT project FROM project_members WHERE username=?', (username,))}


def project_members(project):
    with _conn() as con:
        return [r[0] for r in con.execute('SELECT username FROM project_members WHERE project=? ORDER BY username', (project,))]


def add_project_member(project, username):
    with _lock, _conn() as con:
        con.execute('INSERT OR IGNORE INTO project_members(project, username) VALUES(?, ?)', (project, username))


def remove_project_member(project, username):
    with _lock, _conn() as con:
        con.execute('DELETE FROM project_members WHERE project=? AND username=?', (project, username))


def all_project_members():
    with _conn() as con:
        out = {}
        for r in con.execute('SELECT project, username FROM project_members ORDER BY project, username'):
            out.setdefault(r['project'], []).append(r['username'])
        return out


def project_case_counts():
    with _conn() as con:
        return {r[0]: r[1] for r in con.execute(
            "SELECT project, COUNT(*) FROM cases WHERE project IS NOT NULL AND project!='' GROUP BY project")}


# ---------------- notifications ----------------
def add_notification(username, type_, title, body=None, case_id=None):
    with _lock, _conn() as con:
        cur = con.execute(
            'INSERT INTO notifications(username, type, title, body, case_id, read, created_at) '
            'VALUES(?, ?, ?, ?, ?, 0, ?)',
            (username, type_, title, body, case_id, _now()))
        return cur.lastrowid


def list_notifications(username, unread_only=False, limit=50, type_=None):
    sql = 'SELECT * FROM notifications WHERE username=?'
    args = [username]
    if unread_only:
        sql += ' AND read=0'
    if type_:
        sql += ' AND type=?'
        args.append(type_)
    sql += ' ORDER BY id DESC LIMIT ?'
    args.append(max(1, min(200, int(limit))))
    with _conn() as con:
        return [dict(r) for r in con.execute(sql, args)]


def notification_recent_exists(username, type_, case_id=None, minutes=5):
    cutoff = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() - minutes * 60))
    with _conn() as con:
        row = con.execute(
            "SELECT 1 FROM notifications WHERE username=? AND type=? "
            "AND COALESCE(case_id,'')=COALESCE(?,'') AND created_at>=? LIMIT 1",
            (username, type_, case_id, cutoff)).fetchone()
        return bool(row)


def unread_count(username):
    with _conn() as con:
        return con.execute('SELECT COUNT(*) FROM notifications WHERE username=? AND read=0',
                           (username,)).fetchone()[0]


def mark_notifications_read(username, ids=None):
    with _lock, _conn() as con:
        if ids:
            marks = ','.join('?' * len(ids))
            con.execute('UPDATE notifications SET read=1 WHERE username=? AND id IN (%s)' % marks,
                        [username] + list(ids))
        else:
            con.execute('UPDATE notifications SET read=1 WHERE username=?', (username,))


# ---------------- knowledge docs ----------------
def add_doc(project, title, doc_type, content, created_by):
    with _lock, _conn() as con:
        cur = con.execute(
            'INSERT INTO knowledge_docs(project, title, doc_type, content, created_by, created_at, updated_at) '
            'VALUES(?, ?, ?, ?, ?, ?, ?)',
            (project or '', title, doc_type or 'other', content, created_by, _now(), _now()))
        return cur.lastrowid


def list_docs(project=None):
    with _conn() as con:
        if project:
            rows = con.execute(
                "SELECT * FROM knowledge_docs WHERE project=? OR project='' ORDER BY id DESC",
                (project,)).fetchall()
        else:
            rows = con.execute('SELECT * FROM knowledge_docs ORDER BY id DESC').fetchall()
        return [dict(r) for r in rows]


def get_doc(doc_id):
    with _conn() as con:
        row = con.execute('SELECT * FROM knowledge_docs WHERE id=?', (doc_id,)).fetchone()
        return dict(row) if row else None


def update_doc(doc_id, **fields):
    allowed = {k: v for k, v in fields.items() if k in ('project', 'title', 'doc_type', 'content')}
    if not allowed:
        return
    sets = ', '.join('%s=?' % k for k in allowed)
    with _lock, _conn() as con:
        con.execute('UPDATE knowledge_docs SET %s, updated_at=? WHERE id=?' % sets,
                    list(allowed.values()) + [_now(), doc_id])


def delete_doc(doc_id):
    with _lock, _conn() as con:
        con.execute('DELETE FROM knowledge_docs WHERE id=?', (doc_id,))


# ---------------- analyses ----------------
def put_analysis(rec):
    with _lock, _conn() as con:
        con.execute('INSERT INTO analyses(id, case_id, data, started_at) VALUES(?, ?, ?, ?) '
                    'ON CONFLICT(id) DO UPDATE SET data=excluded.data, started_at=excluded.started_at',
                    (rec.get('id'), rec.get('case_id'), _dump(rec), rec.get('started_at')))


def get_analysis(aid):
    with _conn() as con:
        row = con.execute('SELECT data FROM analyses WHERE id=?', (aid,)).fetchone()
        return _load(row['data']) if row else None


def list_analyses(case_id):
    with _conn() as con:
        return [_load(r['data']) for r in con.execute(
            'SELECT data FROM analyses WHERE case_id=? ORDER BY started_at DESC', (case_id,))]


def analyses_since(since):
    """All analysis records started at/after ``since`` (canonical timestamp)."""
    with _conn() as con:
        return [_load(r['data']) for r in con.execute(
            'SELECT data FROM analyses WHERE started_at>=? ORDER BY started_at ASC', (since,))]


# ---------------- sessions ----------------
def put_session(token, username, expires_at):
    with _lock, _conn() as con:
        con.execute('INSERT OR REPLACE INTO sessions(token, username, expires_at) VALUES(?, ?, ?)',
                    (token, username, expires_at))


def get_session(token):
    with _conn() as con:
        row = con.execute('SELECT username, expires_at FROM sessions WHERE token=?', (token,)).fetchone()
        if not row:
            return None
        if row['expires_at'] < time.time():
            con.execute('DELETE FROM sessions WHERE token=?', (token,))
            return None
        return row['username']


def delete_session(token):
    with _lock, _conn() as con:
        con.execute('DELETE FROM sessions WHERE token=?', (token,))


def delete_user_sessions(username):
    with _lock, _conn() as con:
        con.execute('DELETE FROM sessions WHERE username=?', (username,))


def purge_sessions():
    with _lock, _conn() as con:
        con.execute('DELETE FROM sessions WHERE expires_at < ?', (time.time(),))


# ---------------- migration from v0.2 JSON files ----------------
def migrate_from_json(cases_dir=CASES_DIR, users_path=USERS_PATH):
    """Import v0.2 JSON storage exactly once (idempotent, leaves JSON files untouched)."""
    init()
    with _conn() as con:
        row = con.execute("SELECT value FROM meta WHERE key='migrated_json_v1'").fetchone()
        if row:
            return {'migrated': False, 'reason': 'already_migrated'}
    stats = {'users': 0, 'cases': 0, 'analyses': 0}
    if os.path.exists(users_path):
        try:
            users = json.load(open(users_path, encoding='utf-8'))
            if users:
                with _lock, _conn() as con:
                    for name, data in users.items():
                        con.execute('INSERT OR REPLACE INTO users(username, data) VALUES(?, ?)',
                                    (name, _dump(data)))
                stats['users'] = len(users)
        except Exception:
            pass
    if os.path.isdir(cases_dir):
        for cid in os.listdir(cases_dir):
            cpath = os.path.join(cases_dir, cid, 'case.json')
            if not os.path.exists(cpath):
                continue
            try:
                case = json.load(open(cpath, encoding='utf-8'))
            except Exception:
                continue
            if not case.get('id'):
                case['id'] = cid
            case.setdefault('version', 1)
            if not isinstance(case.get('version'), int):
                case['version_text'] = case.get('version_text') or str(case.get('version'))
                case['version'] = 1
            case.setdefault('created_at', _now())
            case.setdefault('updated_at', case.get('created_at'))
            put_case(case)
            stats['cases'] += 1
            adir = os.path.join(cases_dir, cid, 'analyses')
            if os.path.isdir(adir):
                for name in os.listdir(adir):
                    if not name.endswith('.json'):
                        continue
                    try:
                        rec = json.load(open(os.path.join(adir, name), encoding='utf-8'))
                    except Exception:
                        continue
                    if rec.get('id'):
                        rec['case_id'] = cid
                        put_analysis(rec)
                        stats['analyses'] += 1
    with _lock, _conn() as con:
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('migrated_json_v1', ?)", (_now(),))
    return {'migrated': True, **stats}
