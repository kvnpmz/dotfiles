#!/bin/sh
# Parakeet speech-to-text server (raw text) on port 5095.
# The speech layer on 5093 sits in front of it; Goose talks to the layer.
cd /tmp/audio-bench/parakeet-server || exit 1
ORT=/tmp/audio-bench/onnx/onnxruntime-linux-x64-1.25.1/lib
export ONNXRUNTIME_LIB="$ORT/libonnxruntime.so" LD_LIBRARY_PATH="$ORT"
exec ./parakeet -port 5095 -models ./models -workers 1 -log-level info >> server-5095.log 2>&1
