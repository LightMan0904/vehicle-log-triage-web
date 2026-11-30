#!/usr/bin/env sh
# Start the triage console for Linux/macOS.
# Env: TRIAGE_HOST, TRIAGE_PORT, TRIAGE_DATA_DIR, TRIAGE_PYTHON, TRIAGE_SKILL_DIR
set -e
cd "$(dirname "$0")"

HOST="${TRIAGE_HOST:-127.0.0.1}"
PORT="${TRIAGE_PORT:-8765}"
DATA="${TRIAGE_DATA_DIR:-$PWD/data}"
export TRIAGE_DATA_DIR="$DATA"
export PYTHONIOENCODING=utf-8
export PYTHONUNBUFFERED=1

mkdir -p "$DATA/logs"
LOG="$DATA/logs/app.log"
if [ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 10485760 ]; then
    mv -f "$LOG" "$LOG.1"
fi

echo "Triage console: http://$HOST:$PORT (log: $LOG)"
exec "${TRIAGE_PYTHON:-python3}" -m uvicorn app:app --host "$HOST" --port "$PORT" >> "$LOG" 2>&1
