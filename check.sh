#!/usr/bin/env sh
# Health check for the triage console. Exit 0 = healthy, non-zero = unhealthy.
# Usage: ./check.sh [host] [port]
HOST="${1:-127.0.0.1}"
PORT="${2:-8765}"
URL="http://$HOST:$PORT/api/health"

if command -v curl >/dev/null 2>&1; then
    BODY=$(curl -fsS --max-time 5 "$URL") || { echo "FAIL: $URL unreachable"; exit 1; }
else
    BODY=$(python3 - "$URL" <<'PY'
import sys
import urllib.request
print(urllib.request.urlopen(sys.argv[1], timeout=5).read().decode('utf-8'))
PY
    ) || { echo "FAIL: $URL unreachable"; exit 1; }
fi

if echo "$BODY" | grep -q '"ok": *true'; then
    echo "OK: $BODY"
    exit 0
fi
echo "FAIL: $BODY"
exit 1
