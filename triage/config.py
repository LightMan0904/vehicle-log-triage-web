#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Runtime paths and version info for the triage console.

Single source of truth for the project root, data locations and static assets.
Env overrides (unchanged from v1.0.0):
    TRIAGE_DATA_DIR   data directory (default: <root>/data)
    TRIAGE_DB         override DB file path
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get('TRIAGE_DATA_DIR') or os.path.join(ROOT, 'data')
DB_PATH = os.environ.get('TRIAGE_DB') or os.path.join(DATA_DIR, 'triage.db')
CASES_DIR = os.path.join(DATA_DIR, 'cases')
USERS_PATH = os.path.join(DATA_DIR, 'users.json')
STATIC_DIR = os.path.join(ROOT, 'static')
VERSION_FILE = os.path.join(ROOT, 'VERSION')


def app_version():
    try:
        with open(VERSION_FILE, encoding='utf-8') as f:
            return f.read().strip()
    except Exception:
        return ''
