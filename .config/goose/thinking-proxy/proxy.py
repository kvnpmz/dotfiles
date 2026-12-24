import http.client
import json
import os
import socket
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
CONFIG = json.load(open(os.path.join(DIR, "config.json")))

try:
    from session_effort import session_effort
except Exception:
    def session_effort(_sid, timeout=0.25):
        return None

ROUTES = CONFIG["routes"]
DEFAULT_EFFORT = CONFIG.get("default_effort")
LOG_PATH = os.path.join(DIR, "translations.jsonl")

CC_MAP = {
    "off": "off",
    "none": "off",
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}

CC_NO_OFF = {"deepseek/deepseek-v4-flash-fast"}

# OpenCode: goose collapses its 5 UI levels before sending, so the proxy reads
# the raw level from the session DB and maps it per model.
OC_MAP = {
    "off": "minimal",
    "none": "minimal",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}

# ember has no "none"; minimal is its floor
OC_EMBER = {
    "off": "minimal",
    "none": "minimal",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}

# hy4 only speaks none/high
OC_HY4 = {
    "off": "none",
    "none": "none",
    "minimal": "none",
    "low": "none",
    "medium": "high",
    "high": "high",
    "xhigh": "high",
    "max": "high",
}

# deepseek accepts a real "none"
OC_DEEPSEEK = {
    "off": "none",
    "none": "none",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}

OC_MODEL_MAPS = {
    "muse-ember-1.1-free": OC_EMBER,
    "deepseek-v4.1-flash": OC_DEEPSEEK,
    "hy4": OC_HY4,
    "hy4-flash": OC_HY4,
    "hy4-preview": OC_HY4,
}

HOP_BY_HOP = {
    "host",
    "content-length",
    "connection",
    "accept-encoding",
    "transfer-encoding",
    "keep-alive",
    "proxy-connection",
    "upgrade",
    "te",
    "trailer",
}


def translate(effort, provider, model):
    if effort is None:
        return None
    key = str(effort).strip().lower()
    if provider == "oc":
        return (OC_MODEL_MAPS.get(model) or OC_MAP).get(key)
    out = CC_MAP.get(key)
    if out is None:
        return None
    if model in CC_NO_OFF and out == "off":
        return "low"
    return out


def record(entry):
    try:
        with open(LOG_PATH, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "goose-effort-proxy/1.0"

    def log_message(self, fmt, *args):
        pass

    def _target(self):
        path = self.path
        if not path.startswith("/"):
            return None
        first = path.split("/", 2)[1]
        route = ROUTES.get(first)
        if route is None:
            return None
        rest = path[len(first) + 1:]
        return route, rest

    def _fail(self, code, message):
        body = json.dumps({"error": {"message": message, "type": "proxy_error"}}).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.send_header("connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _forward(self, method, has_body):
        resolved = self._target()
        if resolved is None:
            return self._fail(404, "unknown proxy route: " + self.path)
        route, rest = resolved

        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if (has_body and length) else b""

        provider = route["provider"]
        model = None
        translated = None
        incoming = None

        sid = (self.headers.get("agent-session-id")
               or self.headers.get("x-goose-session")
               or self.headers.get("x-opencode-session"))

        if raw:
            try:
                payload = json.loads(raw)
            except Exception:
                payload = None
            if isinstance(payload, dict):
                model = payload.get("model")
                body_effort = payload.get("thinking_effort") or payload.get("reasoning_effort")
                if payload.get("thinking_effort") is not None:
                    payload.pop("thinking_effort", None)
                db_effort = session_effort(sid)
                # OpenCode: goose sends a collapsed level (max -> high, off -> low),
                # so prefer the raw level recorded in the session.
                if provider == "oc" and db_effort:
                    incoming = db_effort
                else:
                    incoming = body_effort or db_effort
                target = translate(incoming, provider, model)
                if target is None and payload.get("reasoning_effort") is None and DEFAULT_EFFORT:
                    target = translate(DEFAULT_EFFORT, provider, model)
                    if target:
                        incoming = "(default)"
                if target:
                    payload["reasoning_effort"] = target
                    translated = target
                raw = json.dumps(payload).encode()

        headers = {}
        for k, v in self.headers.items():
            if k.lower() not in HOP_BY_HOP:
                headers[k] = v
        headers["user-agent"] = headers.get("user-agent") or "goose/1.62.0"
        if raw:
            headers["content-length"] = str(len(raw))

        host = route["host"]
        conn_cls = http.client.HTTPSConnection if route.get("https", True) else http.client.HTTPConnection
        timeout = route.get("timeout", 900)
        conn = conn_cls(host, timeout=timeout)
        started = time.time()

        try:
            conn.request(method, rest, body=raw if raw else None, headers=headers)
            resp = conn.getresponse()
        except Exception as exc:
            conn.close()
            record({"t": int(started), "provider": provider, "model": model,
                    "in": incoming, "out": None, "error": str(exc)[:200]})
            return self._fail(502, "upstream connect failed: %s" % exc)

        status = resp.status
        out_headers = [(k, v) for k, v in resp.getheaders()
                       if k.lower() not in ("content-length", "transfer-encoding",
                                            "connection", "content-encoding")]

        self.send_response(status)
        for k, v in out_headers:
            self.send_header(k, v)
        self.send_header("connection", "close")
        self.end_headers()
        self.close_connection = True

        streamed = 0
        try:
            reader = getattr(resp, "read1", None)
            while True:
                chunk = reader(4096) if reader else resp.read(4096)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
                streamed += len(chunk)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        finally:
            try:
                resp.close()
            except Exception:
                pass
            conn.close()

        record({"t": int(started), "provider": provider, "model": model,
                "in": incoming, "out": translated, "status": status,
                "bytes": streamed, "ms": int((time.time() - started) * 1000)})

    def do_POST(self):
        self._forward("POST", True)

    def do_GET(self):
        if self.path == "/health":
            return self._fail(200, "ok")
        self._forward("GET", False)

    def do_HEAD(self):
        self._forward("HEAD", False)


def main():
    port = CONFIG.get("port", 8890)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    sys.stderr.write("effort proxy listening on 127.0.0.1:%d\n" % port)
    sys.stderr.flush()
    server.serve_forever()


if __name__ == "__main__":
    main()
