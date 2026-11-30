#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Online SQLite backup / restore (stdlib only).

Backup package = zip(manifest.json, triage.db). Raw log files are NOT included
(they are large and stay in data/cases); the manifest lists per-case attachment
names/sizes so you can verify them after a restore.

Restore is guarded: validate zip structure, sha256, table counts and
`PRAGMA integrity_check` before atomically replacing the DB; the previous DB is
kept as triage.db.bak-<timestamp>.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import time
import zipfile

from triage import config
from triage.storage import repo

FORMAT = 1
MAX_DB_BYTES = 512 * 1024 * 1024      # uncompressed DB in a backup
MAX_MANIFEST_BYTES = 1024 * 1024
REQUIRED_TABLES = {'users', 'cases', 'sessions', 'meta'}


def _app_version():
    try:
        return open(config.VERSION_FILE, encoding='utf-8').read().strip()
    except Exception:
        return ''


def _sha256(path, chunk=1024 * 1024):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _db_info(db_path):
    con = sqlite3.connect(db_path)
    try:
        con.row_factory = sqlite3.Row
        tables = sorted(r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
        counts = {}
        for t in tables:
            try:
                counts[t] = con.execute('SELECT COUNT(*) FROM "%s"' % t).fetchone()[0]
            except Exception:
                counts[t] = -1
        integrity = con.execute('PRAGMA integrity_check').fetchone()[0]
        return {'tables': tables, 'counts': counts, 'integrity': integrity}
    finally:
        con.close()


def make_backup(out_dir):
    """Create a zip backup; returns (zip_path, manifest)."""
    os.makedirs(out_dir, exist_ok=True)
    ts = time.strftime('%Y%m%d-%H%M%S')
    tmp_db = os.path.join(out_dir, 'snapshot-%s.db' % ts)
    repo.backup_to(tmp_db)
    try:
        info = _db_info(tmp_db)
        manifest = {
            'format': FORMAT,
            'app_version': _app_version(),
            'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'db_sha256': _sha256(tmp_db),
            'db_size': os.path.getsize(tmp_db),
            'tables': info['tables'],
            'counts': info['counts'],
            'note': '仅包含 SQLite 元数据库；原始日志/附件仍保存在 data/cases 下，需另行备份。',
        }
        zip_path = os.path.join(out_dir, 'triage-backup-%s.zip' % ts)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as z:
            z.write(tmp_db, 'triage.db')
            z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        manifest['zip_size'] = os.path.getsize(zip_path)
        manifest['zip_sha256'] = _sha256(zip_path)
        manifest['filename'] = os.path.basename(zip_path)
        return zip_path, manifest
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


def _prune_backups(out_dir, keep=20, max_age_days=7):
    try:
        items = []
        now = time.time()
        for name in os.listdir(out_dir):
            if not name.startswith('triage-backup-') or not name.endswith('.zip'):
                continue
            p = os.path.join(out_dir, name)
            items.append((os.path.getmtime(p), p))
        items.sort(reverse=True)
        for i, (mtime, p) in enumerate(items):
            if i >= keep or now - mtime > max_age_days * 86400:
                os.remove(p)
    except Exception:
        pass


def prune_backups(out_dir):
    _prune_backups(out_dir)


def validate_zip(zip_path):
    """Validate a backup zip and return (tmp_dir, db_path, manifest). Caller removes tmp_dir."""
    if not zipfile.is_zipfile(zip_path):
        raise ValueError('不是有效的 zip 备份文件')
    base = os.path.dirname(zip_path)
    tmp_dir = base + '-extract'
    if os.path.exists(tmp_dir):
        shutil.rmtree(tmp_dir, ignore_errors=True)
    os.makedirs(tmp_dir, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as z:
            names = set(z.namelist())
            if 'manifest.json' not in names or 'triage.db' not in names:
                raise ValueError('备份缺少 manifest.json 或 triage.db')
            if z.getinfo('manifest.json').file_size > MAX_MANIFEST_BYTES:
                raise ValueError('manifest.json 过大')
            if z.getinfo('triage.db').file_size > MAX_DB_BYTES:
                raise ValueError('备份数据库过大')
            z.extract('manifest.json', tmp_dir)
            z.extract('triage.db', tmp_dir)
        manifest = json.loads(open(os.path.join(tmp_dir, 'manifest.json'), encoding='utf-8').read())
        db_path = os.path.join(tmp_dir, 'triage.db')
        if manifest.get('format') != FORMAT:
            raise ValueError('不支持的备份格式：%s' % manifest.get('format'))
        got = _sha256(db_path)
        if got != manifest.get('db_sha256'):
            raise ValueError('备份校验失败：sha256 不一致')
        info = _db_info(db_path)
        if info['integrity'] != 'ok':
            raise ValueError('备份数据库完整性校验失败：%s' % info['integrity'])
        missing = REQUIRED_TABLES - set(info['tables'])
        if missing:
            raise ValueError('备份缺少必要表：%s' % ', '.join(sorted(missing)))
        if manifest.get('counts') != info['counts']:
            raise ValueError('备份计数与 manifest 不一致')
        return tmp_dir, db_path, manifest
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def _restore_into(src_db):
    """Copy src_db content into the live DB via SQLite backup API (safe on Windows/WAL)."""
    src = sqlite3.connect(src_db)
    try:
        dst = repo._conn()
        try:
            with dst:
                src.backup(dst)
            try:
                dst.execute('PRAGMA wal_checkpoint(FULL)')
            except Exception:
                pass
        finally:
            dst.close()
    finally:
        src.close()


def restore(zip_path, db_path=None):
    """Validate and restore a backup in place; keeps the previous DB as *.bak-<ts>.

    Uses the SQLite backup API instead of replacing files: on Windows/WAL the
    live DB file is held by open handles, so file-level replacement fails.
    """
    tmp_dir, new_db, manifest = validate_zip(zip_path)
    safety = None
    try:
        if os.path.exists(repo.DB_PATH):
            safety = repo.DB_PATH + '.bak-' + time.strftime('%Y%m%d-%H%M%S')
            repo.backup_to(safety)
        _restore_into(new_db)
        repo.init()
        return {'safety_backup': safety, 'manifest': manifest,
                'restored_counts': _db_info(repo.DB_PATH)['counts']}
    except Exception:
        if safety and os.path.exists(safety):
            try:
                _restore_into(safety)
                repo.init()
            except Exception:
                pass
        raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
