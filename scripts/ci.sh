#!/usr/bin/env bash
# Offline CI checks (no model calls, no server, no real data).
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"

echo "== Python compile =="
"$PY" -m compileall -q triage app.py

echo "== JavaScript syntax =="
node --check static/app.js
node --check static/ui.js

echo "== Offline unit tests =="
"$PY" tests/run_all.py --unit-only
