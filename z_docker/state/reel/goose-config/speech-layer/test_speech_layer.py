"""Speech layer checks with a fake LLM and a fake Parakeet, no network.

Run with: python3 -m unittest test_speech_layer
"""
import http.client
import json
import os
import struct
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import speech_layer as sl

CFG = {"min_words": 3, "same_dictation_pause_seconds": 10, "context_chars": 600,
       "default_language": None, "enabled": True, "llm": {"model": "fake"}}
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
        self.rewrite_gate = None  # a threading.Event that holds rewrites until set

    def __call__(self, cfg, system, text, before=""):
        self.calls.append((system, text, before))
        if self.rewrite_gate and "plain paragraphs" in system:
            self.rewrite_gate.wait(5)
        if self.error:
            raise self.error
        return self.reply if self.reply is not None else "CLEAN:" + text


def new_state():
    return {"target": None, "last": 0.0, "context": []}


def run(raw, llm, state=None, now=100.0, audio_s=None, cfg=CFG):
    state = new_state() if state is None else state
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
        self.assertEqual(out, "CLEAN:so fix the login page")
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
        state = new_state()
        run("Translate to Spanish. First part of it.", FakeLLM(reply="x"), state=state, now=100.0)
        llm = FakeLLM(reply="y")
        _, entry = run("and the second part", llm, state=state, now=104.0, audio_s=3.0)
        self.assertEqual((entry["mode"], entry["target"]), ("translate-cont", "Spanish"))
        self.assertIn("into Spanish", llm.calls[0][0])

    def test_short_piece_still_translates(self):
        state = new_state()
        run("Translate to Spanish. First part of it.", FakeLLM(reply="x"), state=state, now=100.0)
        llm = FakeLLM(reply="Gracias.")
        out, _ = run("Thanks.", llm, state=state, now=102.0, audio_s=1.0)
        self.assertEqual(out, "Gracias.")

    def test_pause_ends_translation(self):
        state = new_state()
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

    def test_filler_only_pieces_are_dropped(self):
        for raw in ("Um", "Like.", "uh, um...", "So.", "You know."):
            llm = FakeLLM()
            out, entry = run(raw, llm)
            self.assertEqual((out, entry["reason"], llm.calls), ("", "filler", []), raw)

    def test_filler_inside_a_sentence_goes_to_the_llm(self):
        llm = FakeLLM()
        run("I say um a lot", llm)
        self.assertEqual(llm.calls[0][1], "I say um a lot")

    def test_edge_fillers_are_stripped_before_the_llm(self):
        llm = FakeLLM()
        run("Uh I'm just testing if that works", llm)
        run("I don't know. I I say um a lot and um", llm)
        run("Um, uh, so the build failed, uhm.", llm)
        self.assertEqual([c[1] for c in llm.calls],
                         ["I'm just testing if that works", "I don't know. I I say um a lot and",
                          "So the build failed"])

    def test_words_that_contain_um_are_kept(self):
        for raw, expected in (("check the album and the drum", "check the album and the drum"),
                              ("ahead of the umbrella stand", "ahead of the umbrella stand"),
                              ("Erin said it, hmmm", "Erin said it")):
            llm = FakeLLM()
            run(raw, llm)
            self.assertEqual(llm.calls[0][1], expected)

    def test_short_after_stripping_returns_the_stripped_text(self):
        out, entry = run("Um, yes", FakeLLM())
        self.assertEqual((out, entry["reason"]), ("Yes", "short"))

    def test_failed_translation_shows_raw_with_trigger(self):
        out, _ = run("Translate to Spanish. Say that again.", FakeLLM(error=OSError("down")))
        self.assertEqual(out, "Translate to Spanish. Say that again.")

    def test_yes_and_okay_are_kept(self):
        for raw in ("Yeah.", "Okay.", "Yes"):
            out, entry = run(raw, FakeLLM())
            self.assertEqual((out, entry["reason"]), (raw, "short"), raw)

    def test_next_piece_sees_the_piece_before(self):
        # The real case: "Like the desktop UI?" alone became "Do you like the desktop UI?"
        state = new_state()
        run("Do I need to restart Goose?", FakeLLM(reply="Do I need to restart Goose?"), state=state, now=100.0)
        llm = FakeLLM(reply="Like the desktop UI?")
        run("Like the desktop UI?", llm, state=state, now=104.9, audio_s=2.1)
        self.assertEqual(llm.calls[0][2], "Do I need to restart Goose?")

    def test_dropped_filler_is_not_context(self):
        state = new_state()
        run("I have a lot of ums in my", FakeLLM(reply="I have a lot of ums in my"), state=state, now=100.0)
        run("Like", FakeLLM(), state=state, now=102.0, audio_s=1.0)
        llm = FakeLLM()
        run("I don't know, I say um a lot", llm, state=state, now=106.0, audio_s=3.9)
        self.assertEqual(llm.calls[0][2], "I have a lot of ums in my")

    def test_long_pause_starts_a_new_dictation(self):
        state = new_state()
        run("first message for goose", FakeLLM(reply="First message for Goose."), state=state, now=100.0)
        llm = FakeLLM()
        run("second message after a break", llm, state=state, now=130.0, audio_s=3.0)
        self.assertEqual(llm.calls[0][2], "")

    def test_translation_survives_a_short_thinking_pause(self):
        state = new_state()
        run("Translate to Spanish. First part of it.", FakeLLM(reply="x"), state=state, now=100.0)
        _, entry = run("and after a pause the rest", FakeLLM(reply="y"), state=state, now=110.0, audio_s=3.0)
        self.assertEqual(entry["mode"], "translate-cont")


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
        self.stage = sl.stage_mod.Stage(os.path.join(self.tmp, "stage.json"))
        self.patches = [mock.patch.object(sl, "load_config", return_value=self.cfg),
                        mock.patch.object(sl, "call_llm", self.llm),
                        mock.patch.object(sl, "_STAGE", self.stage),
                        mock.patch.object(sl, "REWRITE_PATH", os.path.join(sl.DIR, "rewrite.md")),
                        mock.patch.dict(sl.STATE, {"target": None, "last": 0.0, "context": []})]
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

    def test_parakeet_down_says_where_to_look(self):
        self.asr.shutdown()
        self.asr.server_close()
        status, body = self.post(multipart(wav(0.5)))
        self.assertEqual(status, 502)
        self.assertIn("Parakeet is not running at http://127.0.0.1:", body["error"]["message"])
        self.assertIn("README", body["error"]["message"])

    def test_health_and_models_pass_through(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.layer.server_port, timeout=5)
        conn.request("GET", "/health")
        self.assertTrue(json.loads(conn.getresponse().read())["asr_up"])
        conn = http.client.HTTPConnection("127.0.0.1", self.layer.server_port, timeout=5)
        conn.request("GET", "/v1/models")
        self.assertEqual(json.loads(conn.getresponse().read())["data"][0]["id"], "parakeet")

    def stage_call(self, method, path, payload=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.layer.server_port, timeout=5)
        body = None if payload is None else json.dumps(payload).encode()
        conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_open_stager_takes_dictation_out_of_the_chat_box(self):
        self.assertTrue(self.stage_call("POST", "/stage/open")[1]["capturing"])
        self.assertEqual(self.post(multipart(wav(1.0))), (200, {"text": ""}))
        self.assertEqual(self.stage_call("GET", "/stage")[1]["draft"], "Fix the login page.")
        with open(self.cfg["log_path"]) as f:
            self.assertTrue(json.loads(f.readline())["staged"])

    def test_draft_is_context_for_the_next_piece(self):
        self.stage_call("POST", "/stage/open")
        self.post(multipart(wav(1.0)))
        self.post(multipart(wav(1.0)))
        self.assertEqual(self.llm.calls[1][2], "Fix the login page.")

    def test_cleanup_off_still_fills_an_open_stager(self):
        self.cfg["enabled"] = False
        self.stage_call("POST", "/stage/open")
        self.assertEqual(self.post(multipart(wav(1.0))), (200, {"text": ""}))
        self.assertEqual(self.stage_call("GET", "/stage")[1]["draft"], "um so fix the login page")
        self.assertEqual(self.llm.calls, [])

    def test_after_copy_dictation_goes_to_the_chat_box_again(self):
        self.stage_call("POST", "/stage/open")
        self.post(multipart(wav(1.0)))
        self.assertFalse(self.stage_call("POST", "/stage/copied")[1]["capture"])
        self.assertEqual(self.post(multipart(wav(1.0))), (200, {"text": "Fix the login page."}))

    def rewrite(self):
        """Start a rewrite the way the panel does, then poll until it is done."""
        self.assertEqual(self.stage_call("POST", "/stage/rewrite")[1]["busy"], "rewriting")
        return self.rewrite_done()

    def test_rewrite_edit_undo_clear(self):
        self.stage_call("POST", "/stage/open")
        self.post(multipart(wav(1.0)))
        snap = self.stage_call("POST", "/stage/draft", {"text": "fix the login page asap", "base_version": 1})[1]
        self.assertEqual(snap["draft"], "fix the login page asap")
        self.llm.reply = "Fix the login page as soon as possible."
        snap = self.rewrite()
        self.assertEqual(snap["draft"], "Fix the login page as soon as possible.")
        self.assertIn("plain paragraphs", self.llm.calls[-1][0])
        self.assertEqual(self.stage_call("POST", "/stage/undo")[1]["draft"], "fix the login page asap")
        self.assertEqual(self.stage_call("POST", "/stage/clear")[1]["draft"], "")
        self.assertEqual(self.stage_call("POST", "/stage/nope")[0], 404)

    def test_failed_rewrite_keeps_the_draft(self):
        self.stage_call("POST", "/stage/open")
        self.post(multipart(wav(1.0)))
        self.llm.error = OSError("timeout")
        snap = self.rewrite()
        self.assertEqual((snap["draft"], snap["busy"]), ("Fix the login page.", ""))
        self.assertIn("unchanged", snap["note"])

    def test_a_hung_rewrite_is_tried_again_on_a_new_session(self):
        self.stage_call("POST", "/stage/open")
        self.post(multipart(wav(1.0)))
        timeouts = []

        def flaky(cfg, system, text, before=""):
            timeouts.append(cfg["llm"]["timeout_seconds"])
            if len(timeouts) == 1:
                raise TimeoutError("The read operation timed out")
            return "Fix the login page now."

        session = sl.SESSION_ID
        with mock.patch.object(sl, "call_llm", flaky):
            snap = self.rewrite()
        self.assertEqual(snap["draft"], "Fix the login page now.")
        self.assertEqual(timeouts, [30, 60])
        self.assertNotEqual(sl.SESSION_ID, session)

    def test_a_rewrite_that_keeps_timing_out_says_so(self):
        self.stage_call("POST", "/stage/open")
        self.post(multipart(wav(1.0)))
        self.llm.error = TimeoutError("The read operation timed out")
        snap = self.rewrite()
        self.assertEqual(snap["draft"], "Fix the login page.")
        self.assertIn("did not answer in time", snap["note"])
        self.assertEqual(len([c for c in self.llm.calls if "plain paragraphs" in c[0]]), 2)

    def test_rewrite_runs_in_the_background(self):
        # The panel's polls are the capture heartbeat, so a slow rewrite must not hold them up.
        self.stage_call("POST", "/stage/open")
        self.post(multipart(wav(1.0)))
        self.llm.rewrite_gate = threading.Event()
        started = time.monotonic()
        self.assertEqual(self.stage_call("POST", "/stage/rewrite")[1]["busy"], "rewriting")
        snap = self.stage_call("GET", "/stage")[1]
        self.assertLess(time.monotonic() - started, 2)
        self.assertTrue(snap["capturing"])
        edit = self.stage_call("POST", "/stage/draft", {"text": "my edit", "base_version": 1})[1]
        self.assertEqual(edit["draft"], "Fix the login page.")
        self.assertIn("Wait for the rewrite", edit["note"])
        self.assertEqual(self.post(multipart(wav(1.0))), (200, {"text": ""}))  # said meanwhile
        self.llm.rewrite_gate.set()
        snap = self.rewrite_done()
        self.assertEqual(snap["draft"], "Fix the login page. Fix the login page.")

    def rewrite_done(self):
        for _ in range(250):
            snap = self.stage_call("GET", "/stage")[1]
            if not snap["busy"]:
                return snap
            time.sleep(0.02)
        self.fail("the rewrite never finished")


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

    def test_a_failed_call_moves_to_a_new_session(self):
        llm = dict(sl.DEFAULTS["llm"], base_url="http://127.0.0.1:9/v1", timeout_seconds=2)
        session = sl.SESSION_ID
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "test-key"}):
            with self.assertRaises(OSError):
                sl.call_llm({"llm": llm}, "system prompt", "fix it")
        self.assertNotEqual(sl.SESSION_ID, session)

    def test_user_message_with_before(self):
        self.assertEqual(sl.user_message("Like the desktop UI?", "Do I need to restart Goose?"),
                         "<before>\nDo I need to restart Goose?\n</before>\n"
                         "<transcript>\nLike the desktop UI?\n</transcript>")


if __name__ == "__main__":
    unittest.main()
