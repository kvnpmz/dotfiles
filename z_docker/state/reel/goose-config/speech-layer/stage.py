"""Prompt stager state for the speech layer.

While capture is on, cleaned dictation is appended to one draft instead of going to
Goose's chat box. The stager panel (through its MCP extension) edits, rewrites, undoes,
clears and copies that draft. The draft is saved to stage.json, so nothing is lost if
the panel or the layer restarts.

Every change bumps `version`. Edits and rewrites are made against the version the panel
or the LLM started from, and pieces that arrived after it are added back on the end, so
talking while you edit or while a rewrite runs loses nothing.

Capture only counts while the panel is alive (it polls every second). If the panel goes
away, dictation goes back to the chat box within `heartbeat_seconds`. After
`idle_seconds` with no dictation or edits, capture turns itself off.
"""

import json
import os
import threading
import time

KEEP_APPENDS = 100
KEEP_HISTORY = 20


def join(text, piece):
    """Append a piece of dictation with a single space."""
    if not text:
        return piece
    if not piece:
        return text
    return text + piece if text[-1].isspace() else text + " " + piece


class Stage:
    def __init__(self, path, heartbeat_seconds=20, idle_seconds=600, clock=time.time):
        self.path = path
        self.heartbeat_seconds = heartbeat_seconds
        self.idle_seconds = idle_seconds
        self.clock = clock
        self.lock = threading.RLock()
        self.draft = ""
        self.version = 0
        self.capture = False
        self.last_poll = 0.0
        self.last_activity = 0.0
        self.appends = []   # [(version, piece)] for recent dictation
        self.history = []   # [{"draft": text before a rewrite or clear, "after": version it produced}]
        self.busy = ""
        self.note = ""
        self._load()

    # -- persistence ---------------------------------------------------------

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        self.draft = str(data.get("draft") or "")
        self.version = int(data.get("version") or 0)
        self.capture = bool(data.get("capture"))
        self.last_activity = float(data.get("last_activity") or 0.0)
        self.appends = [(int(v), str(p)) for v, p in data.get("appends") or []][-KEEP_APPENDS:]
        self.history = list(data.get("history") or [])[-KEEP_HISTORY:]

    def _save(self):
        data = {"draft": self.draft, "version": self.version, "capture": self.capture,
                "last_activity": self.last_activity, "appends": self.appends[-KEEP_APPENDS:],
                "history": self.history[-KEEP_HISTORY:]}
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            pass

    # -- helpers -------------------------------------------------------------

    def _bump(self, draft, note=""):
        self.draft = draft
        self.version += 1
        self.note = note
        self._save()

    def _merge(self, text, base_version):
        """text plus every piece that arrived after base_version."""
        for version, piece in self.appends:
            if version > base_version:
                text = join(text, piece)
        return text

    def _apply_idle(self, now):
        if self.capture and now - self.last_activity > self.idle_seconds:
            self.capture = False
            self.note = f"Capture paused after {int(self.idle_seconds // 60)} quiet minutes."
            self._save()

    def _remember(self, before):
        self.history.append({"draft": before, "after": self.version + 1})
        del self.history[:-KEEP_HISTORY]

    # -- reads ---------------------------------------------------------------

    def capturing(self):
        """True when dictation should go into the draft right now."""
        with self.lock:
            now = self.clock()
            self._apply_idle(now)
            return self.capture and now - self.last_poll <= self.heartbeat_seconds

    def tail(self, chars):
        with self.lock:
            return self.draft[-chars:] if chars > 0 else ""

    def snapshot(self, poll=False):
        with self.lock:
            now = self.clock()
            if poll:
                self.last_poll = now
            self._apply_idle(now)
            return {
                "draft": self.draft,
                "version": self.version,
                "capture": self.capture,
                "capturing": self.capture and now - self.last_poll <= self.heartbeat_seconds,
                "can_undo": bool(self.history),
                "busy": self.busy,
                "words": len(self.draft.split()),
                "note": self.note,
            }

    # -- changes -------------------------------------------------------------

    def open(self):
        with self.lock:
            now = self.clock()
            self.capture, self.last_poll, self.last_activity, self.note = True, now, now, ""
            self._save()
            return self.snapshot()

    def set_capture(self, on):
        with self.lock:
            self.capture, self.note = bool(on), ""
            if on:
                self.last_activity = self.clock()
            self._save()
            return self.snapshot()

    def append(self, piece):
        piece = (piece or "").strip()
        with self.lock:
            self.last_activity = self.clock()
            if not piece:
                self._save()
                return
            self.appends.append((self.version + 1, piece))
            del self.appends[:-KEEP_APPENDS]
            self._bump(join(self.draft, piece))

    def set_draft(self, text, base_version):
        with self.lock:
            if self.busy:
                self.note = "Wait for the rewrite to finish, then edit."
                return self.snapshot()
            self.last_activity = self.clock()
            merged = self._merge(str(text or ""), int(base_version))
            if merged != self.draft:
                self._bump(merged)
            return self.snapshot()

    def begin_rewrite(self):
        """(draft, version) to rewrite, or None if busy or empty."""
        with self.lock:
            if self.busy or not self.draft.strip():
                return None
            self.busy = "rewriting"
            self.last_activity = self.clock()
            return self.draft, self.version

    def finish_rewrite(self, base, base_version, result):
        with self.lock:
            self.busy = ""
            # Undo must bring back what was said during the rewrite too.
            self._remember(self._merge(base, base_version))
            self._bump(self._merge(result, base_version))
            return self.snapshot()

    def fail_rewrite(self, message):
        with self.lock:
            self.busy, self.note = "", message
            return self.snapshot()

    def undo(self):
        with self.lock:
            if self.busy or not self.history:
                return self.snapshot()
            entry = self.history.pop()
            self.last_activity = self.clock()
            self._bump(self._merge(entry["draft"], entry["after"]))
            return self.snapshot()

    def clear(self):
        """Start a new prompt: keep the old draft for undo and turn capture on."""
        with self.lock:
            if self.busy:
                return self.snapshot()
            if self.draft:
                self._remember(self.draft)
            self.capture, self.last_activity = True, self.clock()
            self._bump("")
            return self.snapshot()

    def copied(self):
        with self.lock:
            self.capture = False
            self.note = "Copied. Paste it with Ctrl+V. Capture is paused."
            self._save()
            return self.snapshot()
