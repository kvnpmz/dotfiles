#!/bin/sh
# HOST ensure the goose thinking proxy is running on 127.0.0.1:8890.
# Idempotent, safe to call anytime. Uses host runit service in ~/.config/service.
set -eu

CONFIG="/home/kevin/.config/goose/thinking-proxy/config.json"
SERVICE="/home/kevin/.config/service/goose-thinking-proxy"
PROXY="/home/kevin/.config/goose/thinking-proxy/proxy.py"

PORT=$(python3 -c "import json;print(json.load(open('$CONFIG'))['port'])" 2>/dev/null || echo 8890)

healthy() {
    curl -s -m 2 -o /dev/null "http://127.0.0.1:$PORT/health"
}

# Already healthy -> nothing to do (does NOT restart or re-apply config.json).
if healthy; then
    exit 0
fi

# Prefer the user's runit service (runsvdir on ~/.config/service).
if command -v sv >/dev/null 2>&1 && [ -f "$SERVICE/run" ]; then
    SVDIR="/home/kevin/.config/service" sv start "$SERVICE" >/dev/null 2>&1 || true
else
    # Fallback: only start if no host proxy.py process is running (ignore container's /root proxy).
    if ! ps -eo user,args | awk -v p="$PROXY" '$1 == "kevin" && index($0, p) > 0 { found=1 } END { exit !found }'; then
        setsid /usr/bin/python3 -B "$PROXY" >/dev/null 2>&1 &
    fi
fi

i=0
while [ "$i" -lt 75 ]; do
    if healthy; then
        exit 0
    fi
    i=$((i + 1))
    sleep 0.2
done

echo "goose-thinking-proxy failed to start on port $PORT" >&2
exit 1
