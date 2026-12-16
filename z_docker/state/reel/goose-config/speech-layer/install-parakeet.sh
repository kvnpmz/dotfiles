#!/bin/sh
# Installs the Parakeet speech-to-text server that Goose dictation uses (port 5095) into a
# folder that survives container restarts. /tmp does not: it is cleared when the container
# starts, which is how the first install (in /tmp/audio-bench) was lost on 2026-12-16.
#
# Same pieces as the first install (Goose chat "Goose STT replacement", 2026-12-14):
#   achetronic/parakeet v0.12.0, ONNX Runtime 1.25.1, int8 Parakeet TDT 0.6B v3 models.
# Safe to run again: it only fetches what is missing. About 1.4 GB.
set -eu
DEST=${1:-/root/.local/share/goose/parakeet-server}
PARAKEET_VERSION=v0.12.0
ORT_VERSION=1.25.1
CRANE_VERSION=v0.20.2
MODELS_IMAGE=ghcr.io/achetronic/parakeet-models-asr-int8:latest
MODEL_FILES="config.json vocab.txt decoder_joint-model.int8.onnx encoder-full.int8.onnx encoder-local.int8.onnx"

mkdir -p "$DEST"
TMP=$(mktemp -d "$DEST/.install.XXXXXX")
trap 'rm -rf "$TMP"' EXIT INT TERM

# 1. The server, checked against the release checksums.
if [ ! -x "$DEST/parakeet" ]; then
    echo "Downloading the Parakeet server $PARAKEET_VERSION"
    mkdir "$TMP/server"
    base=https://github.com/achetronic/parakeet/releases/download/$PARAKEET_VERSION
    curl -fsSL --retry 3 -o "$TMP/server/parakeet-linux-amd64" "$base/parakeet-linux-amd64"
    curl -fsSL --retry 3 -o "$TMP/server/checksums.txt" "$base/checksums.txt"
    (cd "$TMP/server" && grep ' parakeet-linux-amd64$' checksums.txt | sha256sum -c -)
    install -m 755 "$TMP/server/parakeet-linux-amd64" "$DEST/parakeet"
fi

# 2. ONNX Runtime, which the server loads.
if [ ! -f "$DEST/onnxruntime-linux-x64-$ORT_VERSION/lib/libonnxruntime.so" ]; then
    echo "Downloading ONNX Runtime $ORT_VERSION"
    mkdir "$TMP/ort"
    curl -fsSL --retry 3 -o "$TMP/ort/ort.tgz" \
        "https://github.com/microsoft/onnxruntime/releases/download/v$ORT_VERSION/onnxruntime-linux-x64-$ORT_VERSION.tgz"
    tar -xzf "$TMP/ort/ort.tgz" -C "$TMP/ort"
    rm -rf "$DEST/onnxruntime-linux-x64-$ORT_VERSION"
    mv "$TMP/ort/onnxruntime-linux-x64-$ORT_VERSION" "$DEST/"
fi

# 3. The models, unpacked from the server author's model image (crane only reads it).
missing=""
for f in $MODEL_FILES; do [ -s "$DEST/models/asr/int8/$f" ] || missing=1; done
if [ -n "$missing" ]; then
    echo "Downloading the int8 models (about 1.3 GB)"
    mkdir -p "$TMP/crane" "$TMP/models/asr/int8"
    curl -fsSL --retry 3 -o "$TMP/crane/crane.tgz" \
        "https://github.com/google/go-containerregistry/releases/download/$CRANE_VERSION/go-containerregistry_Linux_x86_64.tar.gz"
    tar -xzf "$TMP/crane/crane.tgz" -C "$TMP/crane" crane
    "$TMP/crane/crane" export --platform linux/amd64 "$MODELS_IMAGE" - \
        | tar -x -C "$TMP/models/asr/int8" --strip-components=1 models
    for f in $MODEL_FILES; do
        [ -s "$TMP/models/asr/int8/$f" ] || { echo "model file missing after download: $f" >&2; exit 1; }
    done
    rm -rf "$DEST/models"
    mv "$TMP/models" "$DEST/models"
fi

echo "Parakeet is installed in $DEST"
ls -l "$DEST/parakeet" "$DEST/models/asr/int8"
