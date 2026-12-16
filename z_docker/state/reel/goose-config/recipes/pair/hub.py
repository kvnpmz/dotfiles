#!/usr/bin/env python3
"""Local, push-based event hub for /agt.

  hub.py <pilot> start          start the background hub
  hub.py <pilot> run            run in the foreground
  hub.py <pilot> stop           ask the hub to stop
  hub.py <pilot> state          print the reduced state as JSON

The hub owns pilot/events.jsonl and pilot/state.json. Workers and the driver
push events over a Unix socket; subscribers get every new event immediately.
No polling of ambiguous status files is required for coordination.
"""
import json
import os
import selectors
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hubclient

STOP = False
RISKY = ("curl ", "wget ", "npm install", "pip install", "sudo ", "rm -rf",
         "git push", "ssh ", "scp ", "publish", "deploy")
SAFE = ("rg ", "sed -n", "cat ", "python3 ", "pytest", "npm test",
        "git status", "git diff", "git add", "git commit", "ls ", "pwd", "echo ")
MERGE_OPTIONS = ["Merge", "Request changes", "Reject"]
PERMISSION_OPTIONS = ["Allow once", "Deny"]


def in_scope(pilot: Path, scope: str) -> bool:
    if not scope:
        return True
    try:
        s = Path(scope).resolve()
        roots = [pilot.resolve(), pilot.resolve().parent]
        return any(s == r or r in s.parents for r in roots)
    except Exception:
        return False


def permission_verdict(pilot: Path, req: dict) -> dict:
    kind = req.get("kind") or "permission"
    command = str(req.get("command") or "")
    scope = str(req.get("scope") or "")
    if kind == "permission" and in_scope(pilot, scope) and not any(x in command for x in RISKY):
        if not command or any(x in command for x in SAFE):
            return {"status": "auto", "option": "Allow once", "reason": "safe scoped action"}
    options = req.get("options") or (MERGE_OPTIONS if kind == "merge" else PERMISSION_OPTIONS)
    return {"status": "ask", "options": list(options), "reason": "needs user decision"}


def new_state() -> dict:
    return {
        "cursor": 0,
        "run": {"status": "idle"},
        "workers": {},
        "tasks": {},
        "decisions": {},
        "open_decisions": [],
        "eval": {},
        "last_event": None,
    }


def reduce_event(pilot: Path, state: dict, event: dict) -> list[dict]:
    """Apply one event. Return derived events to append and broadcast."""
    t = event.get("type") or ""
    p = event.get("payload") or {}
    eid = int(event.get("id") or 0)
    actor = event.get("actor") or ""
    state["cursor"] = max(int(state.get("cursor") or 0), eid)
    state["last_event"] = t
    emits: list[dict] = []

    if t == "run.reset":
        fresh = new_state()
        fresh["cursor"] = eid
        state.clear()
        state.update(fresh)
    elif t == "goal.submit":
        state["run"] = {"status": "running", "text": p.get("text") or "", "repo": p.get("repo") or ""}
    elif t in ("board.ready", "task.created"):
        for ticket in (p.get("tickets") or []):
            state["tasks"][str(ticket)] = {"status": p.get("status") or "ready"}
    elif t == "worker.launch":
        role = p.get("role") or actor
        if role:
            state["workers"][role] = {"status": "running", "attempt": p.get("attempt") or 1}
    elif t == "worker.beat":
        role = p.get("role") or actor
        if role:
            w = state["workers"].setdefault(role, {})
            w.update(status="running", seq=p.get("seq"), beat=p.get("beat"))
    elif t == "worker.done":
        role = p.get("role") or actor
        if role:
            state["workers"].setdefault(role, {}).update(status="done", eval_exit=p.get("eval_exit"))
        emits.append({"type": "action", "payload": {
            "name": "run_eval", "role": role, "eval_exit": p.get("eval_exit"), "cause": eid}})
    elif t == "watch.check":
        role = p.get("role") or actor
        if role:
            state["workers"].setdefault(role, {}).update(code=p.get("code"),
                                                         beat_age=p.get("beat_age"))
    elif t == "watch.finding":
        role = p.get("role") or actor
        code = p.get("code") or ""
        mapping = {
            "dead": "mark_failed",
            "silent": "resume_worker",
            "loop": "resume_worker",
            "no_progress": "resume_worker",
            "drift": "ask_user",
            "deadlock": "ask_user",
            "eval_fail": "resume_worker",
            "empty_out": "resume_worker",
        }
        emits.append({"type": "action", "payload": {
            "name": mapping.get(code, "ask_user"), "role": role, "code": code,
            "severity": p.get("sev"), "cause": eid}})
    elif t == "eval.finished":
        exit_code = p.get("exit")
        state["eval"] = {"exit": exit_code, "command": p.get("command") or ""}
        emits.append({"type": "action", "payload": {
            "name": "fix_worker" if exit_code not in (0, "0", None) else "request_merge",
            "exit": exit_code, "cause": eid}})
    elif t == "decision.request":
        req = dict(p)
        did = str(req.get("decision_id") or req.get("req_id") or f"d{eid}")
        verdict = permission_verdict(pilot, req)
        rec = {"id": did, "kind": req.get("kind") or "permission",
               "status": verdict["status"], "option": verdict.get("option"),
               "options": verdict.get("options", []), "reason": verdict["reason"],
               "question": req.get("question") or "", "scope": req.get("scope") or "",
               "command": req.get("command") or ""}
        state["decisions"][did] = rec
        if verdict["status"] == "auto":
            emits.append({"type": "decision.auto", "payload": {"decision_id": did,
                                                                "option": verdict["option"],
                                                                "reason": verdict["reason"]}})
        else:
            state["open_decisions"].append(did)
            emits.append({"type": "decision.open", "payload": {"decision_id": did,
                                                               "kind": rec["kind"],
                                                               "options": rec["options"],
                                                               "question": rec["question"]}})
    elif t == "decision.answer":
        did = str(p.get("decision_id") or "")
        rec = state["decisions"].get(did)
        if rec:
            rec["status"] = "answered"
            rec["option"] = p.get("option")
            rec["answered_by"] = p.get("answered_by") or "unknown"
            if did in state["open_decisions"]:
                state["open_decisions"].remove(did)
            if rec["kind"] == "merge" and p.get("option") == "Merge":
                emits.append({"type": "action", "payload": {
                    "name": "merge_ready", "decision_id": did, "cause": eid}})
            else:
                emits.append({"type": "decision.resolved", "payload": {
                    "decision_id": did, "option": p.get("option")}})
    elif t == "decision.auto":
        did = str(p.get("decision_id") or "")
        if did in state["decisions"]:
            state["decisions"][did]["status"] = "auto"
    elif t == "decision.open":
        did = str(p.get("decision_id") or "")
        if did in state["decisions"] and did not in state["open_decisions"]:
            state["open_decisions"].append(did)
    elif t == "decision.resolved":
        did = str(p.get("decision_id") or "")
        if did in state["open_decisions"]:
            state["open_decisions"].remove(did)
    elif t == "run.report":
        state["run"]["status"] = "reported"
        state["run"]["out"] = p.get("out") or ""
    return emits


def load_events(pilot: Path) -> list[dict]:
    p = hubclient.event_path(pilot)
    out = []
    if p.exists():
        for line in p.read_text(errors="replace").splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def rebuild(pilot: Path, events: list[dict]) -> dict:
    state = new_state()
    for event in events:
        reduce_event(pilot, state, event)
    return state


def save_state(pilot: Path, state: dict) -> None:
    p = pilot / "state.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=1) + "\n", encoding="utf-8")
    tmp.replace(p)


def handle_line(pilot: Path, state: dict, events: list[dict], conn, msg: dict) -> tuple[dict | None, bool]:
    op = msg.get("op")
    if op == "event":
        event = hubclient.append_event(pilot, msg.get("event") or {})
        events.append(event)
        chained = reduce_event(pilot, state, event)
        appended = []
        for out in chained:
            ev = hubclient.append_event(pilot, out)
            events.append(ev)
            appended.append(ev)
        save_state(pilot, state)
        broadcast(appended or [event])
        return {"ok": True, "id": event["id"], "type": event["type"]}, False
    if op == "subscribe":
        after = int(msg.get("after") or 0)
        for ev in [e for e in events if int(e.get("id") or 0) > after]:
            send_conn(conn, ev)
        return None, True
    if op == "state":
        return {"ok": True, "state": state}, False
    if op == "ping":
        return {"ok": True, "pong": True}, False
    if op == "decide":
        req = dict(msg.get("request") or {})
        req["req_id"] = req.get("req_id") or f"r{int(time.time() * 1000)}"
        base = {"type": "decision.request", "actor": req.pop("actor", "driver"), "payload": req}
        event = hubclient.append_event(pilot, base)
        events.append(event)
        chained = reduce_event(pilot, state, event)
        appended = []
        for out in chained:
            ev = hubclient.append_event(pilot, out)
            events.append(ev)
            appended.append(ev)
        save_state(pilot, state)
        broadcast(appended)
        did = req.get("decision_id") or req["req_id"]
        rec = state["decisions"].get(did, {})
        return {"ok": True, "id": event["id"], "decision_id": did,
                "status": rec.get("status"), "option": rec.get("option"),
                "options": rec.get("options", []), "reason": rec.get("reason", "")}, False
    if op == "decide_answer":
        payload = {"decision_id": msg.get("decision_id"), "option": msg.get("option"),
                   "answered_by": msg.get("answered_by") or "user"}
        event = hubclient.append_event(pilot, {"type": "decision.answer",
                                               "actor": payload["answered_by"], "payload": payload})
        events.append(event)
        chained = reduce_event(pilot, state, event)
        appended = []
        for out in chained:
            ev = hubclient.append_event(pilot, out)
            events.append(ev)
            appended.append(ev)
        save_state(pilot, state)
        broadcast([event] + appended)
        rec = state["decisions"].get(str(payload["decision_id"]), {})
        action = next((e.get("payload") for e in appended if e.get("type") == "action"), None)
        return {"ok": True, "id": event["id"], "decision_id": rec.get("id"),
                "status": rec.get("status"), "option": rec.get("option"),
                "action": action}, False
    if op == "shutdown":
        return {"ok": True, "shutdown": True}, True
    return {"ok": False, "error": f"unknown op {op}"}, False


SUBSCRIBERS: dict = {}


def send_conn(conn, event: dict) -> None:
    try:
        conn.sendall(hubclient._line(event))
    except Exception:
        pass


def broadcast(events: list[dict]) -> None:
    for conn in list(SUBSCRIBERS):
        for event in events:
            send_conn(conn, event)


def on_stop(signum, frame):
    global STOP
    STOP = True


def run(pilot: Path) -> int:
    global STOP
    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    pilot.mkdir(parents=True, exist_ok=True)
    events = load_events(pilot)
    state = rebuild(pilot, events)
    save_state(pilot, state)

    sock_path = hubclient.hub_path(pilot)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen(64)
    server.setblocking(False)
    sel = selectors.DefaultSelector()
    sel.register(server, selectors.EVENT_READ, "accept")
    buffers: dict = {}

    while not STOP:
        for key, _ in sel.select(timeout=0.25):
            if key.data == "accept":
                conn, _ = server.accept()
                conn.setblocking(False)
                sel.register(conn, selectors.EVENT_READ, "client")
                buffers[conn] = b""
                continue
            conn = key.fileobj
            try:
                chunk = conn.recv(65536)
            except Exception:
                chunk = b""
            if not chunk:
                sel.unregister(conn)
                SUBSCRIBERS.pop(conn, None)
                buffers.pop(conn, None)
                conn.close()
                continue
            buffers[conn] += chunk
            while b"\n" in buffers[conn]:
                line, buffers[conn] = buffers[conn].split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line.decode("utf-8"))
                except Exception:
                    send_conn(conn, {"ok": False, "error": "bad json"})
                    continue
                reply, subscribe = handle_line(pilot, state, events, conn, msg)
                if reply is not None:
                    send_conn(conn, reply)
                if subscribe:
                    SUBSCRIBERS[conn] = True
                if msg.get("op") == "shutdown":
                    STOP = True
                    break

    for conn in list(SUBSCRIBERS):
        try:
            sel.unregister(conn)
        except Exception:
            pass
        conn.close()
    try:
        sel.unregister(server)
    except Exception:
        pass
    server.close()
    sock_path.unlink(missing_ok=True)
    return 0


def start(pilot: Path) -> int:
    probe = hubclient.send(pilot, {"op": "state"}, timeout=0.4)
    if probe and probe.get("ok"):
        print(f"STEP ok hub already running pid={(pilot / 'hub.pid').read_text().strip() if (pilot / 'hub.pid').exists() else '?'}")
        return 0
    log_dir = pilot / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    log = (log_dir / "hub.log").open("a", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(pilot), "run"],
                            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True)
    (pilot / "hub.pid").write_text(str(proc.pid) + "\n", encoding="utf-8")
    for _ in range(20):
        probe = hubclient.send(pilot, {"op": "state"}, timeout=0.3)
        if probe and probe.get("ok"):
            print(f"STEP ok hub started pid={proc.pid} socket={hubclient.hub_path(pilot)}")
            return 0
        time.sleep(0.15)
    print(f"STEP fail hub did not start; see {log_dir / 'hub.log'}")
    return 1


def stop(pilot: Path) -> int:
    reply = hubclient.send(pilot, {"op": "shutdown"}, timeout=1.0)
    if reply and reply.get("ok"):
        for _ in range(20):
            if not hubclient.hub_path(pilot).exists():
                break
            time.sleep(0.1)
    (pilot / "hub.pid").unlink(missing_ok=True)
    hubclient.hub_path(pilot).unlink(missing_ok=True)
    print("STEP ok hub stopped")
    return 0


def main() -> int:
    a = sys.argv[1:]
    if len(a) < 2:
        print(__doc__)
        return 2
    pilot = Path(a[0]).resolve()
    cmd = a[1]
    if cmd == "start":
        return start(pilot)
    if cmd == "run":
        return run(pilot)
    if cmd == "stop":
        return stop(pilot)
    if cmd == "state":
        reply = hubclient.send(pilot, {"op": "state"}, timeout=1.0)
        if not reply or not reply.get("ok"):
            print("STEP fail hub not running")
            return 1
        print(json.dumps(reply["state"], indent=1))
        return 0
    print(f"STEP fail hub unknown command {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
