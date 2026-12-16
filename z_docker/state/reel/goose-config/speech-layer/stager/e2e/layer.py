"""The real speech layer on a test port, with a fake Parakeet (5197) and fake DeepSeek (5198)."""
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, "/root/.config/goose/speech-layer")
import speech_layer as sl  # noqa: E402

sl.CONFIG_PATH = os.path.join(HERE, "config.json")
sl.STAGE_PATH = os.path.join(HERE, "stage.json")
CALLS = []


class Base(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeASR(Base):
    """The uploaded 'audio' is plain text; hear it back as the transcript."""
    def do_GET(self):
        self.reply({"object": "list", "data": [{"id": "fake-parakeet"}]})

    def do_POST(self):
        m = re.search(rb'filename="[^"]*"[^\r\n]*\r\n(?:[^\r\n]+\r\n)*\r\n(.*?)\r\n--', self.body(), re.S)
        self.reply({"text": m.group(1).decode() if m else ""})


class FakeLLM(Base):
    """Cleanup returns the piece as is. The rewrite takes 1.5 s and adds 'Rewritten: '."""
    def do_GET(self):
        self.reply(CALLS)

    def do_POST(self):
        req = json.loads(self.body())
        system, user = req["messages"][0]["content"], req["messages"][1]["content"]
        text = re.search(r"<transcript>\n(.*)\n</transcript>", user, re.S).group(1)
        rewrite = "plain paragraphs" in system
        CALLS.append({"rewrite": rewrite, "user": user})
        if rewrite and "FAILME" in text:  # lets the harness test a rewrite that fails
            data = b'{"error": "fake failure"}'
            self.send_response(500)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if rewrite:
            time.sleep(1.5)
        self.reply({"choices": [{"message": {"content": ("Rewritten: " + text) if rewrite else text}}]})


for port, handler in ((5197, FakeASR), (5198, FakeLLM)):
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
sys.exit(sl.main(["speech_layer"]))
