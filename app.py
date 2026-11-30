#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility entry point: keeps `uvicorn app:app` (and start scripts) working.

The real implementation currently lives in ``triage/legacy_routes.py``; it will be
split into ``triage/routers/*`` + ``triage/main.py`` in a later version.
"""
from triage.legacy_routes import app  # noqa: F401
