"""The real stager extension, logging here instead of next to server.py."""
import os
import sys
sys.path.insert(0, "/root/.config/goose/speech-layer/stager")
import server  # noqa: E402
server.LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.log")
server.main()
