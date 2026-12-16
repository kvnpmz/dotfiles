#!/usr/bin/env python3
"""Tiny client for the /agt local event hub.

The hub is optional. If it is not running, send_event() appends to the event
log directly, so existing /agt runs keep working unchanged.
"""
import fcntl
import json
import os
import select
import socket
import time
from pathlib import Path

SOCKET = "hub.sock"
EVENTS = "events.jsonl"
EVENT_LOCK = "events.lock"


def hub_path(pilot: Path) -> Path:
    return Path(pilot).resolve() / SOCKET


def event_path(pilot: Path) -> Path:
    return Path(pilot).resolve() / EVENTS


def _line(obj: dict) -> bytes:
    return (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")


def _recv_json(sock: socket.socket, timeout: float) -> dict | None:
    sock.settimeout(timeout)
    buf = b""
    end = time.time() + timeout
    while time.time() < end:
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            return None
        if not chunk:
            return None
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                return json.loads(line.decode("utf-8"))
            except Exception:
                return None
    return None


def append_event(pilot: Path, event: dict) -> dict:
    """Append a complete event under a file lock. Used by the hub and fallback."""
    p = event_path(pilot)
    p.parent.mkdir(parents=True, exist_ok=True)
    lock = p.with_name(EVENT_LOCK).open("a+")
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        last = 0
        if p.exists():
            try:
                for line in p.read_text(errors="replace").splitlines():
                    if line.strip():
                        last = max(last, int(json.loads(line).get("id") or 0))
            except Exception:
                pass
        event = dict(event)
        event["id"] = last + 1
        event.setdefault("ts", round(time.time(), 3))
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, separators=(",", ":")) + "\n")
        return event


def send(pilot: Path, message: dict, timeout: float = 1.0) -> dict | None:
    """Send one request to the hub. None means the hub is unavailable."""
    sock = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(str(hub_path(pilot)))
        sock.sendall(_line(message))
        return _recv_json(sock, timeout)
    except Exception:
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def send_event(pilot: Path, type_: str, actor: str = "router", payload: dict | None = None,
               timeout: float = 1.0) -> int:
    """Push an event to the hub, with a safe file-log fallback."""
    event = {"type": type_, "actor": actor, "payload": payload or {}}
    reply = send(pilot, {"op": "event", "event": event}, timeout)
    if reply and isinstance(reply.get("id"), int):
        return int(reply["id"])
    return int(append_event(pilot, event)["id"])


def subscribe(pilot: Path, after: int = 0, timeout: float = 240.0):
    """Yield events after `after` until timeout. Used by tick.py."""
    sock = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(str(hub_path(pilot)))
        sock.sendall(_line({"op": "subscribe", "after": int(after)}))
        sock.settimeout(timeout)
        buf = b""
        end = time.time() + timeout
        while time.time() < end:
            remaining = max(0.1, end - time.time())
            sock.settimeout(remaining)
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                return
            if not chunk:
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    yield json.loads(line.decode("utf-8"))
                except Exception:
                    continue
    except Exception:
        return
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
