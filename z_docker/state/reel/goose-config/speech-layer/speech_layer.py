#!/usr/bin/env python3
"""Goose speech layer: cleans up or translates dictation between Goose and Parakeet.

Goose's dictation (OpenAI provider, OPENAI_HOST=http://127.0.0.1:5093) posts audio
here. This server gets the raw text from Parakeet (asr_url), asks the LLM in
config.json to clean it up or translate it, and returns the result in the same
OpenAI shape. Any failure returns Parakeet's raw text, so a problem here never
breaks dictation.

  python3 speech_layer.py                 serve on listen_port
  python3 speech_layer.py --text "..."    run the LLM step on some text and print it
  python3 -m unittest test_speech_layer   run the tests
"""

import datetime
import http.client
import json
import os
import re
import struct
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIR = os.path.dirname(os.path.abspath(__file__))
if DIR not in sys.path:
    sys.path.insert(0, DIR)
import stage as stage_mod  # noqa: E402

CONFIG_PATH = os.path.join(DIR, "config.json")
PROMPT_PATH = os.path.join(DIR, "prompt.md")
REWRITE_PATH = os.path.join(DIR, "rewrite.md")
GLOSSARY_PATH = os.path.join(DIR, "glossary.txt")
STAGE_PATH = os.path.join(DIR, "stage.json")

DEFAULTS = {
    "listen_port": 5093,
    "asr_url": "http://127.0.0.1:5095",
    "enabled": True,
    "default_language": None,
    "min_words": 3,
    "same_dictation_pause_seconds": 10,
    "context_chars": 600,
    "stage_heartbeat_seconds": 20,
    "stage_idle_minutes": 10,
    "rewrite_timeout_seconds": 60,
    "rewrite_max_tokens": 4000,
    "log_path": "log.jsonl",
    "llm": {
        "base_url": "https://opencode.ai/zen/go/v1",
        "model": "deepseek-v4.1-flash",
        "reasoning_effort": "none",
        "temperature": 0.2,
        "max_tokens": 2000,
        "timeout_seconds": 6,
        "api_key_env": "OPENCODE_API_KEY",
        "secrets_file": "/root/.config/goose/secrets.yaml",
        "session_header": "x-opencode-session",
    },
}

LANGUAGES = {
    name.lower(): name
    for name in (
        "English Spanish French German Italian Portuguese Dutch Polish Russian "
        "Ukrainian Czech Slovak Swedish Danish Norwegian Finnish Greek Hungarian "
        "Romanian Bulgarian Croatian Serbian Slovenian Estonian Latvian Lithuanian "
        "Maltese Turkish Arabic Hebrew Hindi Bengali Urdu Punjabi Tamil Chinese "
        "Mandarin Cantonese Japanese Korean Vietnamese Thai Indonesian Malay Tagalog "
        "Filipino Swahili Persian Farsi Catalan Basque Galician Irish Welsh "
        "Icelandic Afrikaans"
    ).split()
}

# "translate to Spanish ..." or "okay, translate this into French: ..." at the very start.
_FILLER = r"(?:(?:ok(?:ay)?|so|um+|uh+|hey|alright|please)\b[\s,.!]*)*"
TRIGGER_RE = re.compile(
    r"^\s*" + _FILLER + r"translate(?:\s+this)?\s+(?:to|into)\s+([a-z]+)\b"
    r"(?:[\s,]+please\b)?[\s,.:;!-]*",
    re.IGNORECASE,
)

# A piece that is nothing but filler ("Um", "Like.", "uh, um") is dropped without asking the LLM.
FILLER_ONLY_RE = re.compile(
    r"^[\s,.!?…-]*(?:(?:u+m+|u+h+m*|e+r+m*|a+h+|h+m+|m+h*m+|like|so|well|you know|i mean)"
    r"[\s,.!?…-]*)+$",
    re.IGNORECASE,
)

# "um"/"uh" at the start or end of a piece. People say "um" right before they pause, which is
# exactly where Goose cuts, and the LLM tends to keep a trailing one. Fillers in the middle
# stay with the LLM, since "I say um a lot" uses the word on purpose.
_EDGE = r"(?:u+m+|u+h+m*|e+r+m*|a+h+|h+m+)"
LEADING_FILLER_RE = re.compile(r"^(?:\s*" + _EDGE + r"\b[\s,.!?…-]*)+", re.IGNORECASE)
TRAILING_FILLER_RE = re.compile(r"(?:[\s,]*\b" + _EDGE + r")+[\s,.!?…-]*$", re.IGNORECASE)

# Goose cuts a dictation into pieces at each pause and sends them one after another.
# Handle one piece at a time so they come back in order, and remember the pieces
# of the current dictation so each one is cleaned with what came just before it.
LOCK = threading.Lock()
STATE = {"target": None, "last": 0.0, "context": []}
_KEY_CACHE = {}
SESSION_ID = str(uuid.uuid4())  # OpenCode Go routes requests by session; see new_session()


def new_session():
    """Move to a new OpenCode session after a failure. OpenCode Go routes every request of a
    session the same way. On 2026-12-16 three rewrites in a row hung for 60 s on the layer's
    one long-lived session, while a fresh session did the same draft in 2 s."""
    global SESSION_ID
    SESSION_ID = str(uuid.uuid4())


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        sys.stderr.write(f"config.json unreadable ({e}); passing raw text through\n")
        return dict(DEFAULTS, enabled=False)
    return {**DEFAULTS, **cfg, "llm": {**DEFAULTS["llm"], **cfg.get("llm", {})}}


def load_glossary(path=GLOSSARY_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            lines = [line.split("#", 1)[0].strip() for line in f]
    except OSError:
        return []
    return [line for line in lines if line]


def detect_trigger(text):
    """(language, rest) when text starts with "translate to <language>", else (None, text)."""
    m = TRIGGER_RE.match(text or "")
    if not m:
        return None, text
    language = LANGUAGES.get(m.group(1).lower())
    rest = text[m.end():].strip()
    if not language or not rest:
        # "Translate this to Python ..." or a bare "Translate this to Spanish."
        # is a request for Goose, not for this layer.
        return None, text
    return language, rest


def form_field(body, name):
    """Value of a small multipart form field, or None."""
    m = re.search(
        rb'name="' + re.escape(name.encode()) + rb'"[^\r\n]*\r\n(?:[^\r\n]+\r\n)*\r\n([^\r\n]*)',
        body,
    )
    return m.group(1).decode("utf-8", "replace").strip() if m else None


def wav_seconds(body):
    """Length in seconds of the first WAV file inside body (a multipart upload), or None."""
    try:
        i = body.find(b"RIFF")
        if i < 0 or body[i + 8:i + 12] != b"WAVE":
            return None
        pos, byte_rate = i + 12, None
        while pos + 8 <= len(body):
            cid = body[pos:pos + 4]
            size = struct.unpack("<I", body[pos + 4:pos + 8])[0]
            if cid == b"fmt " and size >= 16:
                byte_rate = struct.unpack("<I", body[pos + 16:pos + 20])[0]
            elif cid == b"data":
                if not byte_rate:
                    return None
                avail = len(body) - (pos + 8)
                n = avail if size in (0, 0xFFFFFFFF) else min(size, avail)
                return n / byte_rate
            pos += 8 + size + (size & 1)
    except struct.error:
        return None
    return None


def language_rule(target, default_language):
    keep = "Keep names, code, file names, and commands as they are."
    if target:
        return f"Translate the message into {target}. Write natural {target} that keeps the meaning and tone. {keep}"
    if default_language:
        return (f"Write the result in {default_language}. If the speaker used another language, "
                f"translate it into {default_language}. {keep}")
    return "Keep the speaker's language. Do not translate."


def build_prompt(template, target, default_language, glossary):
    return (template
            .replace("{{LANGUAGE_RULE}}", language_rule(target, default_language))
            .replace("{{GLOSSARY}}", ", ".join(glossary) if glossary else "(none)"))


def postprocess(out, raw):
    """Strip wrappers some models put around the answer."""
    out = re.sub(r"<think>.*?</think>", "", out or "", flags=re.S).strip()
    out = re.sub(r"^<transcript>\s*|\s*</transcript>$", "", out).strip()
    m = re.match(r"(cleaned(?: (?:text|message))?|translation|output|result)\s*:\s*", out, re.I)
    if m and not re.match(re.escape(m.group(1)), (raw or "").lstrip(), re.I):
        out = out[m.end():]
    raw_start = (raw or "").lstrip()[:1]
    for left, right in (('"', '"'), ("“", "”")):
        if len(out) >= 2 and out.startswith(left) and out.endswith(right) and raw_start != left:
            out = out[1:-1].strip()
    return out.strip()


def problem(raw, out, translating):
    """Why the LLM output should not be used, or None."""
    if not out.strip():
        return "empty"
    if len(out) > (3 if translating else 2) * len(raw) + 80:
        return "too_long"  # most likely it answered the message instead of cleaning it
    return None


def api_key(llm):
    env = llm.get("api_key_env", "OPENCODE_API_KEY")
    if os.environ.get(env):
        return os.environ[env]
    path = llm.get("secrets_file", DEFAULTS["llm"]["secrets_file"])
    mtime = os.path.getmtime(path)
    cached = _KEY_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    import yaml
    with open(path, encoding="utf-8") as f:
        key = (yaml.safe_load(f) or {}).get(env)
    if not key:
        raise RuntimeError(f"{env} not found in {path}")
    _KEY_CACHE[path] = (mtime, str(key))
    return str(key)


def user_message(text, before=""):
    head = f"<before>\n{before}\n</before>\n" if before else ""
    return f"{head}<transcript>\n{text}\n</transcript>"


def call_llm(cfg, system, text, before=""):
    llm = cfg["llm"]
    u = urllib.parse.urlsplit(llm["base_url"])
    body = {
        "model": llm["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_message(text, before)},
        ],
        "stream": False,
        "temperature": llm.get("temperature", 0.2),
        "max_tokens": llm.get("max_tokens", 2000),
    }
    if llm.get("reasoning_effort"):
        body["reasoning_effort"] = llm["reasoning_effort"]
    conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + api_key(llm),
               "User-Agent": "goose-speech-layer/1.0"}
    if llm.get("session_header"):
        headers[llm["session_header"]] = SESSION_ID
    conn = conn_cls(u.hostname, u.port, timeout=llm.get("timeout_seconds", 10))
    try:
        conn.request("POST", u.path.rstrip("/") + "/chat/completions", body=json.dumps(body).encode(),
                     headers=headers)
        resp = conn.getresponse()
        data = resp.read()
    except Exception:
        new_session()
        raise
    finally:
        conn.close()
    if resp.status != 200:
        new_session()
        raise RuntimeError(f"HTTP {resp.status}: {data[:200].decode('utf-8', 'replace')}")
    return json.loads(data)["choices"][0]["message"].get("content") or ""


def process_text(cfg, raw, audio_s, now, state=None, llm=None, template=None, glossary=None,
                 before_text=None):
    """Clean up or translate one piece of dictation. Returns (text, log entry)."""
    state = STATE if state is None else state
    llm = llm or call_llm
    entry = {"ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
             "raw": raw, "audio_s": round(audio_s, 2) if audio_s else None}

    # A piece belongs to the current dictation when the silence before it (time since
    # the last piece minus its own length) is short. Otherwise start fresh.
    pause = now - state.get("last", 0.0) - (audio_s or 0)
    if pause > cfg.get("same_dictation_pause_seconds", 10):
        state["target"], state["context"] = None, []
    state["last"] = now

    target, text = detect_trigger(raw)
    if target:
        mode = "translate"
        state["target"] = target
    elif state.get("target"):
        target, mode = state["target"], "translate-cont"
    else:
        mode = "clean"
    entry.update(mode=mode, target=target)

    text = strip_edge_fillers(text)
    if not text or FILLER_ONLY_RE.match(text):
        entry.update(out="", used="drop", reason="filler")
        return "", entry
    fallback = raw if target else text  # a failed translation shows the raw words, trigger included

    default_language = cfg.get("default_language")
    if not target and not default_language and len(text.split()) < cfg.get("min_words", 3):
        entry.update(out=text, used="raw", reason="short")
        remember(state, text)
        return text, entry

    if template is None:
        with open(PROMPT_PATH, encoding="utf-8") as f:
            template = f.read()
    if glossary is None:
        glossary = load_glossary()
    if before_text is None:
        before = " ".join(state.get("context", []))[-cfg.get("context_chars", 600):]
    else:  # the stager's draft is the context while capturing
        before = before_text
    started = time.monotonic()
    try:
        prompt = build_prompt(template, target, default_language, glossary)
        out = postprocess(llm(cfg, prompt, text, before), text)
    except Exception as e:  # network, auth, bad JSON: fall back to Parakeet's words
        entry.update(out=fallback, used="raw", reason=f"llm_error: {type(e).__name__}: {e}"[:300],
                     llm_ms=int((time.monotonic() - started) * 1000))
        remember(state, fallback)
        return fallback, entry
    entry["llm_ms"] = int((time.monotonic() - started) * 1000)
    bad = problem(text, out, bool(target or default_language))
    if bad:
        entry.update(out=fallback, used="raw", reason=bad, rejected=out[:2000])
        remember(state, fallback)
        return fallback, entry
    entry.update(out=out, used="llm")
    remember(state, out)
    return out, entry


def strip_edge_fillers(text):
    """Drop um/uh at the start and end of a piece, keeping a leading capital letter."""
    stripped = TRAILING_FILLER_RE.sub("", LEADING_FILLER_RE.sub("", text or "")).strip()
    if stripped and stripped != (text or "").strip() and text.lstrip()[:1].isupper():
        stripped = stripped[0].upper() + stripped[1:]
    return stripped


def remember(state, text):
    """Keep the last few pieces of the current dictation as context for the next one."""
    if text.strip():
        context = state.setdefault("context", [])
        context.append(text.strip())
        del context[:-6]


_STAGE = None
_STAGE_LOCK = threading.Lock()


def get_stage(cfg=None):
    """The one prompt-stager draft, loaded from stage.json on first use."""
    global _STAGE
    with _STAGE_LOCK:
        if _STAGE is None:
            cfg = cfg or load_config()
            _STAGE = stage_mod.Stage(STAGE_PATH,
                                     heartbeat_seconds=cfg.get("stage_heartbeat_seconds", 20),
                                     idle_seconds=cfg.get("stage_idle_minutes", 10) * 60)
        return _STAGE


def rewrite_stage(cfg, stg, llm=None, background=False):
    """Second pass: rewrite the whole draft into one clear prompt. The draft is kept on failure.

    The panel uses background=True: this returns at once with the draft marked busy and the
    panel sees the result on its next poll, so no call waits on the LLM and the polls (the
    capture heartbeat) keep going while it runs."""
    begun = stg.begin_rewrite()
    if begun is None:
        return stg.snapshot()
    if not background:
        return _rewrite(cfg, stg, begun, llm)

    def run():
        try:
            _rewrite(cfg, stg, begun, llm)
        except Exception as e:  # never leave the draft stuck as busy
            stg.fail_rewrite(f"Rewrite failed ({type(e).__name__}). Your draft is unchanged.")

    threading.Thread(target=run, name="rewrite", daemon=True).start()
    return stg.snapshot()


def _rewrite(cfg, stg, begun, llm=None):
    llm = llm or call_llm
    base, base_version = begun
    entry = {"ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
             "mode": "rewrite", "raw": base}
    started = time.monotonic()
    try:
        with open(REWRITE_PATH, encoding="utf-8") as f:
            template = f.read()
        prompt = build_prompt(template, None, cfg.get("default_language"), load_glossary())
        # A rewrite normally takes 2 to 10 s. If the first try fails or hangs, try once more
        # on a new session (see new_session) before giving up.
        tries = (cfg.get("rewrite_first_try_seconds", 30), cfg.get("rewrite_timeout_seconds", 60))
        for i, timeout in enumerate(tries):
            rcfg = dict(cfg, llm=dict(cfg["llm"], timeout_seconds=timeout,
                                      max_tokens=cfg.get("rewrite_max_tokens", 4000)))
            try:
                out = postprocess(llm(rcfg, prompt, base), base)
                bad = problem(base, out, bool(cfg.get("default_language")))
                if bad:
                    raise ValueError(f"the model returned something {bad.replace('_', ' ')}")
                break
            except Exception as e:
                if i == len(tries) - 1:
                    raise
                entry["retry"] = f"{type(e).__name__}: {e}"[:200]
                new_session()
    except Exception as e:
        entry.update(used="fail", reason=f"{type(e).__name__}: {e}"[:300],
                     llm_ms=int((time.monotonic() - started) * 1000))
        write_log(cfg, entry)
        if isinstance(e, TimeoutError):
            return stg.fail_rewrite("Rewrite failed: DeepSeek did not answer in time. "
                                    "Your draft is unchanged. Try again.")
        return stg.fail_rewrite(f"Rewrite failed ({type(e).__name__}). Your draft is unchanged.")
    entry.update(used="llm", out=out, llm_ms=int((time.monotonic() - started) * 1000))
    write_log(cfg, entry)
    return stg.finish_rewrite(base, base_version, out)


def write_log(cfg, entry):
    path = os.path.join(DIR, cfg.get("log_path", "log.jsonl"))
    try:
        if os.path.exists(path) and os.path.getsize(path) > 5_000_000:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def forward(cfg, method, path, headers, body, timeout=120):
    """Send a request on to Parakeet and return (status, content type, body)."""
    u = urllib.parse.urlsplit(cfg.get("asr_url", DEFAULTS["asr_url"]))
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    keep = {k: v for k, v in headers.items() if k.lower() in ("content-type", "authorization", "accept")}
    if method in ("POST", "PUT", "PATCH"):
        keep["Content-Length"] = str(len(body))
    try:
        conn.request(method, path, body=body or None, headers=keep)
        resp = conn.getresponse()
        return resp.status, resp.getheader("Content-Type", "application/octet-stream"), resp.read()
    finally:
        conn.close()


def parakeet_down(cfg, e):
    """The error Goose shows when Parakeet is not answering."""
    return (f"speech layer: Parakeet is not running at {cfg.get('asr_url', DEFAULTS['asr_url'])} "
            f"(see ~/.config/goose/speech-layer/README.md): {e}")


class Handler(BaseHTTPRequestHandler):
    server_version = "goose-speech-layer/1.0"

    def log_message(self, fmt, *args):
        pass

    def _body(self):
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            parts = []
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    return b"".join(parts)
                parts.append(self.rfile.read(size))
                self.rfile.readline()
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def _send(self, status, ctype, data):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, obj):
        self._send(status, "application/json", json.dumps(obj, ensure_ascii=False).encode())

    def do_GET(self):
        if self.path.split("?")[0].rstrip("/") == "/stage":
            return self._json(200, get_stage().snapshot(poll=True))  # the panel's heartbeat
        if self.path.split("?")[0].rstrip("/") == "/health":
            cfg = load_config()
            try:
                asr_up = forward(cfg, "GET", "/v1/models", {}, b"", timeout=2)[0] == 200
            except OSError:
                asr_up = False
            return self._json(200, {"ok": True, "asr_up": asr_up, "enabled": cfg.get("enabled", True),
                                    "model": cfg["llm"]["model"]})
        self._passthrough(b"")

    def do_POST(self):
        body = self._body()
        path = self.path.split("?")[0].rstrip("/")
        if path.startswith("/stage/"):
            return self._stage(path, body)
        if path.endswith("/audio/transcriptions"):
            return self._transcribe(body)
        self._passthrough(body)

    def _stage(self, path, body):
        try:
            args = json.loads(body or b"{}")
        except ValueError:
            args = {}
        args = args if isinstance(args, dict) else {}
        stg = get_stage()
        actions = {
            "/stage/open": stg.open,
            "/stage/capture": lambda: stg.set_capture(bool(args.get("on"))),
            "/stage/draft": lambda: stg.set_draft(args.get("text", ""), args.get("base_version", 0)),
            "/stage/rewrite": lambda: rewrite_stage(load_config(), stg, background=True),
            "/stage/undo": stg.undo,
            "/stage/clear": stg.clear,
            "/stage/copied": stg.copied,
        }
        if path not in actions:
            return self._json(404, {"error": {"message": f"unknown stage action: {path}"}})
        try:
            return self._json(200, actions[path]())
        except (TypeError, ValueError) as e:
            return self._json(400, {"error": {"message": str(e)}})

    def _passthrough(self, body):
        cfg = load_config()
        try:
            status, ctype, data = forward(cfg, self.command, self.path, self.headers, body)
        except OSError as e:
            return self._json(502, {"error": {"message": parakeet_down(cfg, e)}})
        self._send(status, ctype, data)

    def _transcribe(self, body):
        arrived = time.monotonic()
        with LOCK:
            cfg = load_config()
            started = time.monotonic()
            try:
                status, ctype, data = forward(cfg, "POST", self.path, self.headers, body)
            except OSError as e:
                return self._json(502, {"error": {"message": parakeet_down(cfg, e)}})
            asr_ms = int((time.monotonic() - started) * 1000)
            fmt = (form_field(body, "response_format") or "json").lower()
            if status != 200 or fmt not in ("json", "verbose_json", "text"):
                return self._send(status, ctype, data)
            if fmt == "text":
                raw, obj = data.decode("utf-8", "replace").strip(), None
            else:
                try:
                    obj = json.loads(data)
                except ValueError:
                    return self._send(status, ctype, data)
                raw = obj.get("text") if isinstance(obj, dict) else None
                if not isinstance(raw, str):
                    return self._send(status, ctype, data)
            stg = get_stage(cfg)
            staging = stg.capturing()
            enabled = cfg.get("enabled", True)
            if not enabled and not staging:
                return self._send(status, ctype, data)
            try:
                if enabled:
                    out, entry = process_text(
                        cfg, raw, wav_seconds(body), arrived,
                        before_text=stg.tail(cfg.get("context_chars", 600)) if staging else None)
                else:  # cleanup is off, but the open stager still collects the words as heard
                    out, entry = raw, {"ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                                       "raw": raw, "out": raw, "used": "raw", "reason": "disabled"}
            except Exception as e:  # a bug here must not cost the user their dictation
                out, entry = raw, {"raw": raw, "out": raw, "used": "raw", "reason": f"bug: {e!r}"[:300]}
            if staging:
                # The stager panel is open: the words go into its draft, not the chat box.
                stg.append(out)
                entry["staged"] = True
                out = ""
            entry["asr_ms"] = asr_ms
            write_log(cfg, entry)
            if obj is None:
                return self._send(200, "text/plain; charset=utf-8", out.encode())
            obj["text"] = out
            self._json(200, obj)


def main(argv):
    if len(argv) >= 3 and argv[1] == "--text":
        out, entry = process_text(load_config(), " ".join(argv[2:]), None, time.monotonic(),
                                  state={"target": None, "last": 0.0, "context": []})
        print(out)
        print(json.dumps({k: entry.get(k) for k in ("mode", "target", "used", "reason", "llm_ms")}),
              file=sys.stderr)
        return 0
    cfg = load_config()
    port = int(os.environ.get("SPEECH_LAYER_PORT") or cfg.get("listen_port", 5093))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    print(f"goose speech layer on 127.0.0.1:{port} -> {cfg['asr_url']} + {cfg['llm']['model']}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
