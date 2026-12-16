#!/bin/sh
# Speech layer on port 5093: Parakeet text in, cleaned or translated text out.
exec /usr/bin/python3 /root/.config/goose/speech-layer/speech_layer.py >> /root/.config/goose/speech-layer/server.log 2>&1
