"""Prompt Stager extension checks against a fake speech layer, no clipboard.

Run with: python3 -m unittest test_server
"""
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import server

SNAP = {"draft": "Fix the login page.", "version": 3, "capture": True, "capturing": True,
        "can_undo": False, "busy": "", "words": 4, "note": ""}


class FakeLayer(BaseHTTPRequestHandler):
    seen = []
    draft = SNAP["draft"]

    def log_message(self, *args):
        pass

    def do_GET(self):
        FakeLayer.seen.append(("GET", self.path, None))
        self._reply(dict(SNAP, draft=FakeLayer.draft))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"] or 0)) or b"{}")
        FakeLayer.seen.append(("POST", self.path, body))
        reply = dict(SNAP, draft=FakeLayer.draft)
        if self.path == "/stage/copied":
            reply.update(capture=False, capturing=False)
        self._reply(reply)

    def _reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ProtocolTests(unittest.TestCase):
    def test_initialize_and_discover(self):
        self.assertEqual(server.handle("initialize", {})["serverInfo"]["name"], "prompt_stager")
        with self.assertRaises(KeyError):
            server.handle("server/discover", {})

    def test_only_stage_open_is_for_the_model(self):
        tools = {t["name"]: t for t in server.handle("tools/list", {})["tools"]}
        self.assertEqual(tools["stage_open"]["_meta"]["ui"]["resourceUri"], server.URI)
        for name, tool in tools.items():
            if name != "stage_open":
                self.assertEqual(tool["_meta"]["ui"]["visibility"], ["app"], name)

    def test_panel_resource(self):
        out = server.handle("resources/read", {"uri": server.URI})["contents"][0]
        self.assertEqual(out["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("Prompt Stager", out["text"])
        with self.assertRaises(KeyError):
            server.handle("resources/read", {"uri": "ui://other"})


class ToolTests(unittest.TestCase):
    def setUp(self):
        FakeLayer.seen = []
        FakeLayer.draft = SNAP["draft"]
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeLayer)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.patch = mock.patch.object(server, "LAYER", f"http://127.0.0.1:{self.srv.server_port}")
        self.patch.start()
        server.LOG_PATH = os.devnull

    def tearDown(self):
        self.patch.stop()
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, name, args=None):
        return server.handle("tools/call", {"name": name, "arguments": args or {}})

    def test_open_turns_capture_on_and_shows_the_panel(self):
        out = self.call("stage_open")
        self.assertEqual(out["_meta"]["ui"]["resourceUri"], server.URI)
        self.assertEqual(FakeLayer.seen[-1][:2], ("POST", "/stage/open"))

    def test_state_and_edit_pass_through(self):
        self.assertEqual(self.call("stage_state")["structuredContent"]["version"], 3)
        self.call("stage_set_draft", {"text": "new text", "base_version": 3})
        self.assertEqual(FakeLayer.seen[-1], ("POST", "/stage/draft", {"text": "new text", "base_version": 3}))
        self.call("stage_capture", {"on": False})
        self.assertEqual(FakeLayer.seen[-1], ("POST", "/stage/capture", {"on": False}))
        for name, path in (("stage_rewrite", "/stage/rewrite"), ("stage_undo", "/stage/undo"),
                           ("stage_clear", "/stage/clear")):
            self.call(name)
            self.assertEqual(FakeLayer.seen[-1][:2], ("POST", path))

    def test_copy_puts_the_draft_on_the_clipboard_then_pauses(self):
        with mock.patch.object(server, "copy_to_clipboard") as clip:
            out = self.call("stage_copy")
        clip.assert_called_once_with("Fix the login page.")
        self.assertEqual(FakeLayer.seen[-1][:2], ("POST", "/stage/copied"))
        self.assertFalse(out["structuredContent"]["capture"])

    def test_failed_copy_keeps_capture_on(self):
        with mock.patch.object(server, "copy_to_clipboard", side_effect=RuntimeError("no display")):
            out = self.call("stage_copy")
        self.assertTrue(out["isError"])
        self.assertNotIn("/stage/copied", [p for _, p, _ in FakeLayer.seen])

    def test_empty_draft_is_not_copied(self):
        FakeLayer.draft = "  "
        with mock.patch.object(server, "copy_to_clipboard") as clip:
            out = self.call("stage_copy")
        clip.assert_not_called()
        self.assertIn("Nothing to copy", out["content"][0]["text"])

    def test_layer_down(self):
        self.patch.stop()
        with mock.patch.object(server, "LAYER", "http://127.0.0.1:9"):
            self.assertTrue(self.call("stage_state")["isError"])
            out = self.call("stage_open")
            self.assertEqual(out["_meta"]["ui"]["resourceUri"], server.URI)  # panel still shows
        self.patch.start()


if __name__ == "__main__":
    unittest.main()
