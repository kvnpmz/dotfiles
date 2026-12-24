#!/bin/sh
# Ensure the thinking proxy is running. Idempotent, safe to call anytime.
# Used by rc.local on boot and callable by hand after a container rebuild.
set -eu

PORT=$(python3 -c "import json;print(json.load(open('/root/.config/goose/thinking-proxy/config.json'))['port'])" 2>/dev/null || echo 8890)

if curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/health" 2>/dev/null; then
    exit 0
fi

# Prefer runit so it restarts on crash; fall back to a bare process.
if command -v runsv >/dev/null 2>&1 && [ -d /etc/service/goose-thinking-proxy ]; then
    if ! pgrep -f "runsv goose-thinking-proxy" >/dev/null 2>&1; then
        ( cd /etc/service && setsid /usr/bin/runsv goose-thinking-proxy >/dev/null 2>&1 & )
    fi
else
    if ! pgrep -f "thinking-proxy/proxy.py" >/dev/null 2>&1; then
        setsid /usr/bin/python3 /root/.config/goose/thinking-proxy/proxy.py >/dev/null 2>&1 &
    fi
fi

# Wait for the socket. runit bootstraps its supervise dir first, so give it room.
i=0
while [ "$i" -lt 150 ]; do
    if curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/health" 2>/dev/null; then
        exit 0
    fi
    i=$((i + 1))
    sleep 0.2
done

echo "goose-thinking-proxy failed to start" >&2
exit 1
