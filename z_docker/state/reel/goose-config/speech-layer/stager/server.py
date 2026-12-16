#!/usr/bin/env python3
"""prompt_stager: MCP extension for the Prompt Stager panel.

Plain JSON-RPC 2.0 over stdio, the same shape as the Session Monitor's server. The
draft lives in the speech layer (http://127.0.0.1:5093/stage); this server is a thin
bridge for the panel, plus the clipboard copy. wl-copy needs the desktop's Wayland
session, which Goose passes on to its extensions.

  stage_open       model  shows the panel and turns capture on
  stage_state      app    the current draft (also the panel's heartbeat)
  stage_capture    app    turn capture on or off
  stage_set_draft  app    save an edit made in the panel
  stage_rewrite    app    start a DeepSeek rewrite of the whole draft (runs in the layer)
  stage_undo       app    undo the last rewrite or new prompt
  stage_clear      app    start a new prompt (capture turns on)
  stage_copy       app    copy the draft to the clipboard (capture pauses)
"""
import json
import os
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
URI = "ui://prompt-stager/panel"
PANEL_PATH = os.path.join(HERE, "panel.html")
LOG_PATH = os.path.join(HERE, "server.log")
LAYER = os.environ.get("STAGER_LAYER_URL", "http://127.0.0.1:5093")
APP_ONLY = {"ui": {"visibility": ["app"]}}
NO_ARGS = {"type": "object", "properties": {}}

TOOLS = [
    {
        "name": "stage_open",
        "description": "Show the Prompt Stager panel in this chat and start capturing dictation.",
        "inputSchema": NO_ARGS,
        "_meta": {"ui": {"resourceUri": URI}},
    },
    {"name": "stage_state", "description": "App-only: the current draft.",
     "inputSchema": NO_ARGS, "_meta": APP_ONLY},
    {"name": "stage_capture", "description": "App-only: turn capture on or off.",
     "inputSchema": {"type": "object", "properties": {"on": {"type": "boolean"}}, "required": ["on"]},
     "_meta": APP_ONLY},
    {"name": "stage_set_draft", "description": "App-only: save an edit made in the panel.",
     "inputSchema": {"type": "object",
                     "properties": {"text": {"type": "string"}, "base_version": {"type": "integer"}},
                     "required": ["text", "base_version"]},
     "_meta": APP_ONLY},
    {"name": "stage_rewrite", "description": "App-only: rewrite the whole draft into one clear prompt.",
     "inputSchema": NO_ARGS, "_meta": APP_ONLY},
    {"name": "stage_undo", "description": "App-only: undo the last rewrite or new prompt.",
     "inputSchema": NO_ARGS, "_meta": APP_ONLY},
    {"name": "stage_clear", "description": "App-only: start a new prompt.",
     "inputSchema": NO_ARGS, "_meta": APP_ONLY},
    {"name": "stage_copy", "description": "App-only: copy the draft to the clipboard.",
     "inputSchema": NO_ARGS, "_meta": APP_ONLY},
]

SIMPLE = {
    "stage_undo": "/stage/undo",
    "stage_clear": "/stage/clear",
}


def log(*parts):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(p) for p in parts) + "\n")
    except OSError:
        pass


def text_result(text, structured=None, meta=None, is_error=False):
    out = {"content": [{"type": "text", "text": text}]}
    if structured is not None:
        out["structuredContent"] = structured
    if meta:
        out["_meta"] = meta
    if is_error:
        out["isError"] = True
    return out


def layer(method, path, payload=None, timeout=10):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(LAYER + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def copy_to_clipboard(text):
    env = dict(os.environ)
    env.setdefault("WAYLAND_DISPLAY", "wayland-1")
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/1000")
    # wl-copy stays in the background to serve the clipboard, so never wait on its output.
    done = subprocess.run(["wl-copy"], input=text.encode("utf-8"), env=env, timeout=5,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RuntimeError(f"wl-copy exited with {done.returncode}")


def summary(snap):
    words = snap.get("words", 0)
    state = "capturing" if snap.get("capturing") else "paused"
    return f"{words} words, {state}."


def call_tool(name, args):
    args = args if isinstance(args, dict) else {}
    if name == "stage_open":
        try:
            layer("POST", "/stage/open", {})
            text = "The prompt stager is open and capturing dictation."
        except (urllib.error.URLError, OSError) as e:
            text = f"The prompt stager is open, but the speech layer is not reachable: {e}"
        # Always show the panel; it reports problems itself.
        return text_result(text, meta={"ui": {"resourceUri": URI}})
    try:
        if name == "stage_state":
            snap = layer("GET", "/stage")
        elif name == "stage_capture":
            snap = layer("POST", "/stage/capture", {"on": bool(args.get("on"))})
        elif name == "stage_set_draft":
            snap = layer("POST", "/stage/draft", {"text": str(args.get("text") or ""),
                                                  "base_version": int(args.get("base_version") or 0)})
        elif name == "stage_rewrite":  # starts it; the panel's polls pick up the result
            snap = layer("POST", "/stage/rewrite", {})
        elif name in SIMPLE:
            snap = layer("POST", SIMPLE[name], {})
        elif name == "stage_copy":
            snap = layer("GET", "/stage")
            if not (snap.get("draft") or "").strip():
                return text_result("Nothing to copy yet.", structured=snap)
            try:
                copy_to_clipboard(snap["draft"])
            except Exception as e:
                return text_result(f"Copy failed: {e}", is_error=True)
            snap = layer("POST", "/stage/copied", {})
        else:
            return text_result(f"unknown tool: {name}", is_error=True)
    except (urllib.error.URLError, OSError) as e:
        return text_result(f"The speech layer is not reachable on {LAYER}: {e}", is_error=True)
    return text_result(summary(snap), structured=snap)


def handle(method, params):
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion") or "2025-06-18",
            "capabilities": {"tools": {"listChanged": False}, "resources": {}},
            "serverInfo": {"name": "prompt_stager", "version": "1.0.0"},
        }
    if method == "server/discover":
        # Goose 1.62 probes discovery first and falls back to initialize when it is
        # refused (found while building the Session Monitor), so refuse it.
        raise KeyError("server/discover is not supported")
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = params.get("name")
        if name != "stage_state":  # the panel polls every second; keep the log readable
            log("CALL", name)
        return call_tool(name, params.get("arguments") or {})
    if method == "resources/list":
        return {"resources": [{"uri": URI, "name": "Prompt Stager panel",
                               "mimeType": "text/html;profile=mcp-app"}]}
    if method == "resources/read":
        uri = params.get("uri")
        if uri != URI:
            raise KeyError(f"unknown resource: {uri}")
        with open(PANEL_PATH, "r", encoding="utf-8") as f:
            html = f.read()
        return {"contents": [{"uri": URI, "mimeType": "text/html;profile=mcp-app", "text": html}]}
    raise KeyError(method)


def main():
    log("START pid", os.getpid())
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or msg.get("id") is None:
            continue  # notification
        try:
            out = {"jsonrpc": "2.0", "id": msg["id"],
                   "result": handle(msg.get("method"), msg.get("params") or {})}
        except KeyError as e:
            out = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": str(e)}}
        except Exception as e:
            log("ERROR", msg.get("method"), repr(e))
            log(traceback.format_exc())
            out = {"jsonrpc": "2.0", "id": msg["id"],
                   "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}}
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    log("EXIT")


if __name__ == "__main__":
    main()
