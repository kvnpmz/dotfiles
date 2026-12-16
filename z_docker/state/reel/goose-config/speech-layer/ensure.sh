#!/bin/sh
# Ensure Parakeet (5095) and the speech layer (5093) are running for Goose dictation.
# Idempotent, safe to call anytime. Called from /etc/rc.local on boot.
DIR=/root/.config/goose/speech-layer

up() { curl -s -m 2 -o /dev/null "$1" 2>/dev/null; }

start() {
    name=$1 script=$2
    # Prefer runit so it restarts on crash; fall back to a bare process.
    if command -v runsv >/dev/null 2>&1 && [ -d "/etc/service/$name" ]; then
        if ! pgrep -f "runsv $name" >/dev/null 2>&1; then
            ( cd /etc/service && setsid /usr/bin/runsv "$name" >/dev/null 2>&1 & )
        fi
    elif ! pgrep -f "$script" >/dev/null 2>&1; then
        setsid "$script" >/dev/null 2>&1 &
    fi
}

wait_up() {
    i=0
    while [ "$i" -lt 300 ]; do
        up "$1" && return 0
        i=$((i + 1))
        sleep 0.2
    done
    return 1
}

status=0
up http://127.0.0.1:5095/v1/models || start goose-parakeet "$DIR/run-parakeet.sh"
up http://127.0.0.1:5093/health || start goose-speech-layer "$DIR/run-speech-layer.sh"
wait_up http://127.0.0.1:5095/v1/models || { echo "goose-parakeet failed to start" >&2; status=1; }
wait_up http://127.0.0.1:5093/health || { echo "goose-speech-layer failed to start" >&2; status=1; }
exit $status
