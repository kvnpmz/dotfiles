"""Speech layer checks with a fake LLM and a fake Parakeet, no network.

Run with: python3 -m unittest test_speech_layer
"""
import http.client
import json
import os
import struct
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import speech_layer as sl

CFG = {"min_words": 3, "continue_slack_seconds": 2.5, "default_language": None,
       "enabled": True, "llm": {"model": "fake"}}
TEMPLATE = "Rule: {{LANGUAGE_RULE}}\nNames: {{GLOSSARY}}"


def wav(seconds, rate=16000):
    n = int(seconds * rate) * 2
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)
    return (b"RIFF" + struct.pack("<I", 36 + n) + b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt
            + b"data" + struct.pack("<I", n) + b"\0" * n)


def multipart(audio, fmt="json"):
    b = b"----x"
    return (b"--" + b + b'\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
            b"Content-Type: audio/wav\r\n\r\n" + audio + b"\r\n--" + b
            + b'\r\nContent-Disposition: form-data; name="response_format"\r\n\r\n' + fmt.encode()
            + b"\r\n--" + b + b"--\r\n")


class FakeLLM:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    def __call__(self, cfg, system, text):
        self.calls.append((system, text))
        if self.error:
            raise self.error
        return self.reply if self.reply is not None else "CLEAN:" + text


def run(raw, llm, state=None, now=100.0, audio_s=None, cfg=CFG):
    state = {"target": None, "last": 0.0} if state is None else state
    return sl.process_text(cfg, raw, audio_s, now, state=state, llm=llm,
                           template=TEMPLATE, glossary=["Marv", "Gus"])


class TriggerTests(unittest.TestCase):
    def test_plain_trigger(self):
        self.assertEqual(sl.detect_trigger("Translate to Spanish. Say that again."),
                         ("Spanish", "Say that again."))

    def test_filler_and_this_into(self):
        self.assertEqual(sl.detect_trigger("Okay, so translate this into French: the build is done"),
                         ("French", "the build is done"))

    def test_please_after_language(self):
        self.assertEqual(sl.detect_trigger("translate to German please, where is the log"),
                         ("German", "where is the log"))

    def test_not_a_language_is_a_request_for_goose(self):
        raw = "Translate this to Python and run the tests"
        self.assertEqual(sl.detect_trigger(raw), (None, raw))

    def test_nothing_after_trigger_is_a_request_for_goose(self):
        raw = "Translate this to Spanish."
        self.assertEqual(sl.detect_trigger(raw), (None, raw))

    def test_only_at_start(self):
        raw = "Can you translate to Spanish the README"
        self.assertEqual(sl.detect_trigger(raw), (None, raw))


class FormatTests(unittest.TestCase):
    def test_wav_length_inside_multipart(self):
        self.assertAlmostEqual(sl.wav_seconds(multipart(wav(2.5))), 2.5, places=2)

    def test_not_wav(self):
        self.assertIsNone(sl.wav_seconds(b"--x\r\nwebm bytes"))

    def test_form_field(self):
        self.assertEqual(sl.form_field(multipart(wav(0.1), "verbose_json"), "response_format"), "verbose_json")
        self.assertIsNone(sl.form_field(multipart(wav(0.1)), "language"))

    def test_wrappers_are_stripped(self):
        self.assertEqual(sl.postprocess('<think>hmm</think>"Fix the login page."', "um fix it"),
                         "Fix the login page.")
        self.assertEqual(sl.postprocess("Cleaned text: Fix it.", "um fix it"), "Fix it.")

    def test_quotes_kept_when_speaker_quoted(self):
        self.assertEqual(sl.postprocess('"Hello" is what she said', '"hello" is what she said'),
                         '"Hello" is what she said')


class ProcessTests(unittest.TestCase):
    def test_clean_uses_llm_with_glossary(self):
        llm = FakeLLM()
        out, entry = run("um so fix the login page", llm)
        self.assertEqual(out, "CLEAN:um so fix the login page")
        self.assertEqual((entry["mode"], entry["used"]), ("clean", "llm"))
        self.assertIn("Do not translate", llm.calls[0][0])
        self.assertIn("Marv, Gus", llm.calls[0][0])

    def test_short_text_skips_llm(self):
        llm = FakeLLM()
        out, entry = run("Yes.", llm)
        self.assertEqual((out, entry["reason"], llm.calls), ("Yes.", "short", []))

    def test_translate_strips_trigger(self):
        llm = FakeLLM(reply="Dilo otra vez.")
        out, entry = run("Translate to Spanish. Say that again.", llm)
        self.assertEqual(out, "Dilo otra vez.")
        self.assertEqual(llm.calls[0][1], "Say that again.")
        self.assertIn("into Spanish", llm.calls[0][0])
        self.assertEqual((entry["mode"], entry["target"]), ("translate", "Spanish"))

    def test_next_piece_keeps_translating(self):
        state = {"target": None, "last": 0.0}
        run("Translate to Spanish. First part of it.", FakeLLM(reply="x"), state=state, now=100.0)
        llm = FakeLLM(reply="y")
        _, entry = run("and the second part", llm, state=state, now=104.0, audio_s=3.0)
        self.assertEqual((entry["mode"], entry["target"]), ("translate-cont", "Spanish"))
        self.assertIn("into Spanish", llm.calls[0][0])

    def test_short_piece_still_translates(self):
        state = {"target": None, "last": 0.0}
        run("Translate to Spanish. First part of it.", FakeLLM(reply="x"), state=state, now=100.0)
        llm = FakeLLM(reply="Gracias.")
        out, _ = run("Thanks.", llm, state=state, now=102.0, audio_s=1.0)
        self.assertEqual(out, "Gracias.")

    def test_pause_ends_translation(self):
        state = {"target": None, "last": 0.0}
        run("Translate to Spanish. First part of it.", FakeLLM(reply="x"), state=state, now=100.0)
        _, entry = run("a new message for goose", FakeLLM(), state=state, now=130.0, audio_s=3.0)
        self.assertEqual((entry["mode"], entry["target"]), ("clean", None))
        self.assertIsNone(state["target"])

    def test_default_language(self):
        cfg = dict(CFG, default_language="English")
        llm = FakeLLM(reply="Thanks.")
        out, _ = run("Gracias.", llm, cfg=cfg)
        self.assertEqual(out, "Thanks.")
        self.assertIn("in English", llm.calls[0][0])

    def test_llm_error_returns_raw(self):
        out, entry = run("please fix the login page", FakeLLM(error=OSError("down")))
        self.assertEqual((out, entry["used"]), ("please fix the login page", "raw"))
        self.assertIn("llm_error", entry["reason"])

    def test_answer_instead_of_cleanup_is_rejected(self):
        raw = "what is the capital of France"
        out, entry = run(raw, FakeLLM(reply="The capital of France is Paris. " * 10))
        self.assertEqual((out, entry["reason"]), (raw, "too_long"))

    def test_empty_reply_returns_raw(self):
        out, entry = run("please fix the login page", FakeLLM(reply="  "))
        self.assertEqual((out, entry["reason"]), ("please fix the login page", "empty"))


class FakeASR(BaseHTTPRequestHandler):
    text = "um so fix the login page"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._reply({"object": "list", "data": [{"id": "parakeet"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self._reply({"text": self.text})

    def _reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.asr = ThreadingHTTPServer(("127.0.0.1", 0), FakeASR)
        threading.Thread(target=self.asr.serve_forever, daemon=True).start()
        self.tmp = tempfile.mkdtemp()
        self.cfg = dict(CFG, asr_url=f"http://127.0.0.1:{self.asr.server_port}",
                        log_path=os.path.join(self.tmp, "log.jsonl"))
        self.llm = FakeLLM(reply="Fix the login page.")
        self.patches = [mock.patch.object(sl, "load_config", return_value=self.cfg),
                        mock.patch.object(sl, "call_llm", self.llm),
                        mock.patch.dict(sl.STATE, {"target": None, "last": 0.0})]
        for p in self.patches:
            p.start()
        self.layer = ThreadingHTTPServer(("127.0.0.1", 0), sl.Handler)
        threading.Thread(target=self.layer.serve_forever, daemon=True).start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        for s in (self.layer, self.asr):
            s.shutdown()
            s.server_close()

    def post(self, body, chunked=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.layer.server_port, timeout=5)
        headers = {"Content-Type": "multipart/form-data; boundary=----x"}
        if chunked:
            conn.request("POST", "/v1/audio/transcriptions", body=iter([body[:100], body[100:]]),
                         headers=headers, encode_chunked=True)
        else:
            conn.request("POST", "/v1/audio/transcriptions", body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_round_trip_and_log(self):
        self.assertEqual(self.post(multipart(wav(1.0))), (200, {"text": "Fix the login page."}))
        with open(self.cfg["log_path"]) as f:
            entry = json.loads(f.readline())
        self.assertEqual((entry["raw"], entry["used"], entry["audio_s"]),
                         ("um so fix the login page", "llm", 1.0))

    def test_chunked_upload(self):
        self.assertEqual(self.post(multipart(wav(0.5)), chunked=True), (200, {"text": "Fix the login page."}))

    def test_disabled_passes_raw_through(self):
        self.cfg["enabled"] = False
        self.assertEqual(self.post(multipart(wav(0.5))), (200, {"text": "um so fix the login page"}))
        self.assertEqual(self.llm.calls, [])

    def test_health_and_models_pass_through(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.layer.server_port, timeout=5)
        conn.request("GET", "/health")
        self.assertTrue(json.loads(conn.getresponse().read())["asr_up"])
        conn = http.client.HTTPConnection("127.0.0.1", self.layer.server_port, timeout=5)
        conn.request("GET", "/v1/models")
        self.assertEqual(json.loads(conn.getresponse().read())["data"][0]["id"], "parakeet")


class FakeChat(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeChat.seen.append((self.path, dict(self.headers), body))
        data = json.dumps({"choices": [{"message": {"content": "Fixed."}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class CallLLMTests(unittest.TestCase):
    def test_request_shape(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeChat)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        llm = dict(sl.DEFAULTS["llm"], base_url=f"http://127.0.0.1:{srv.server_port}/zen/go/v1")
        try:
            with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "test-key"}):
                self.assertEqual(sl.call_llm({"llm": llm}, "system prompt", "um fix it"), "Fixed.")
        finally:
            srv.shutdown()
            srv.server_close()
        path, headers, body = FakeChat.seen[-1]
        headers = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(path, "/zen/go/v1/chat/completions")
        self.assertEqual(headers["authorization"], "Bearer test-key")
        self.assertEqual(headers["x-opencode-session"], sl.SESSION_ID)
        self.assertEqual((body["model"], body["reasoning_effort"]), ("deepseek-v4.1-flash", "none"))
        self.assertEqual(body["messages"][1]["content"], "<transcript>\num fix it\n</transcript>")


if __name__ == "__main__":
    unittest.main()
