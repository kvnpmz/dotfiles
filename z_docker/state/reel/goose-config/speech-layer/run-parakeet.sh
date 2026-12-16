#!/bin/sh
# Parakeet speech-to-text server (raw text) on port 5095.
# The speech layer on 5093 sits in front of it; Goose talks to the layer.
# Installed by install-parakeet.sh into a folder that survives container restarts.
# (It used to run from /tmp/audio-bench, which is cleared when the container starts.)
PARAKEET_DIR=/root/.local/share/goose/parakeet-server
ORT=$PARAKEET_DIR/onnxruntime-linux-x64-1.25.1/lib
if [ ! -x "$PARAKEET_DIR/parakeet" ] || [ ! -f "$ORT/libonnxruntime.so" ] \
   || [ ! -s "$PARAKEET_DIR/models/asr/int8/config.json" ]; then
    echo "$(date '+%F %T') Parakeet is not installed in $PARAKEET_DIR." \
         "Run /root/.config/goose/speech-layer/install-parakeet.sh" >> /root/.config/goose/speech-layer/server.log
    sleep 10  # runit tries again; don't spin
    exit 1
fi
cd "$PARAKEET_DIR" || exit 1
export ONNXRUNTIME_LIB="$ORT/libonnxruntime.so" LD_LIBRARY_PATH="$ORT"
exec ./parakeet -port 5095 -models ./models -workers 1 -log-level info >> server-5095.log 2>&1
