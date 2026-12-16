#!/usr/bin/env python3
"""Sensor and waiter. No model, no session, no network.

  status.py <pilot> --beat <role>            worker heartbeat (seq + 1)
  status.py <pilot> --done <role> <exit>     worker finished, record eval exit
  status.py <pilot>                          print one line per worker
  status.py <pilot> --json                   structured state per worker
  status.py <pilot> --check                  one sensor pass: facts/*.json + watch.jsonl + ALERT
  status.py <pilot> --watch <sev> <role> <code> [evidence-json]   watchdog finding, deduped
  status.py <pilot> --unread                 watch lines after the cursor, then advance it
  status.py <pilot> --wait <secs>            poll until terminal or timeout (cap 240)
  status.py <pilot> --clear-alert            remove ALERT after the router handled it

Exit codes: 0 ok/terminal, 1 alert, 2 failed, 3 still running.

One clock only: time.time() epoch seconds written by Python. No ISO strings, no
file mtimes in comparisons. Progress is judged by the monotonic seq counter.
"""
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hubclient

ROLES = tuple(role.strip() for role in os.environ.get("PAIR_ROLES", "b,c").split(",") if role.strip())
STALL = float(os.environ.get("PAIR_STALL", "360"))       # 6 min
WAIT_CAP = 240


def alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def etimes(pid: int) -> int:
    if pid <= 0:
        return -1
    try:
        out = subprocess.run(["ps", "-o", "etimes=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out) if out else -1
    except Exception:
        return -1


def load(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except Exception:
        return {} if default is None else default


def save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)


def log_state(p: Path) -> dict:
    st = {"complete": False, "error": False, "bytes": 0}
    if not p.exists():
        return st
    size = p.stat().st_size
    st["bytes"] = size
    with p.open("rb") as f:
        if size > 400_000:
            f.seek(size - 400_000)
        tail = f.read().decode("utf-8", "replace")
    st["complete"] = '"type":"complete"' in tail
    st["error"] = '"type":"error"' in tail
    return st


def out_lines(p: Path) -> int:
    if not p.exists():
        return 0
    try:
        return sum(1 for line in p.read_text(errors="replace").splitlines() if line.strip())
    except Exception:
        return 0


def call_sigs(p: Path, keep: int = 8) -> list[str]:
    """Hashes of the last tool calls. No text leaves this function."""
    sigs = []
    if not p.exists():
        return sigs
    size = p.stat().st_size
    with p.open("rb") as f:
        if size > 400_000:
            f.seek(size - 400_000)
        lines = f.read().decode("utf-8", "replace").splitlines()
    for line in lines:
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") != "message":
            continue
        for c in (ev.get("message") or {}).get("content") or []:
            if c.get("type") != "toolRequest":
                continue
            args = (c.get("toolCall") or {}).get("value", {}).get("arguments")
            sigs.append(hashlib.sha256(json.dumps(args, sort_keys=True, default=str)
                                       .encode()).hexdigest()[:12])
    return sigs[-keep:]


def repeat_run(sigs: list[str]) -> int:
    if not sigs:
        return 0
    last, n = sigs[-1], 0
    for s in reversed(sigs):
        if s != last:
            break
        n += 1
    return n


def board_view(pilot: Path):
    """Board rows, scope file set, and count of rows blocked on an unfinished dep."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import board as board_mod
        rows = board_mod.parse((pilot / "board.md").read_text())
    except Exception:
        return [], set(), 0
    files, blocked = set(), 0
    by_ticket = {r["ticket"]: r for r in rows}
    for r in rows:
        if r.get("files") and r["files"] != "-":
            for f in r["files"].split(","):
                if f.strip():
                    files.add(f.strip())
        dep = r.get("deps", "-")
        if dep not in {"", "-"}:
            d = by_ticket.get(dep)
            if d is None or d.get("status") != "done":
                blocked += 1
    return rows, files, blocked


def out_of_scope(pilot: Path, files: set) -> int:
    """Count changed paths that no board row claims. Paths never leave this function."""
    meta = load(pilot / "meta" / "b.json") or load(pilot / "meta" / "c.json")
    repo = meta.get("repo") or str(pilot.parent)
    try:
        res = subprocess.run(["git", "-C", repo, "status", "--porcelain"],
                             capture_output=True, text=True, timeout=10)
    except Exception:
        return -1
    if res.returncode != 0:
        return -1
    n = 0
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        if path.startswith("pilot/") or path.startswith(".goose"):
            continue
        if path in files:
            continue
        n += 1
    return n


def state(pilot: Path, role: str) -> dict:
    meta = load(pilot / "meta" / f"{role}.json")
    pid = int(meta.get("pid") or 0)
    beat = float(meta.get("beat") or 0)
    age = time.time() - beat if beat else -1.0
    if age < 0:
        age = 0.0
    lg = log_state(pilot / "log" / f"{role}.log")
    is_alive = alive(pid)
    if meta.get("status") == "done":
        st = "done"
    elif lg["complete"]:
        st = "done"
    elif lg["error"] and not is_alive:
        st = "failed"
    elif not meta:
        st = "pending"
    elif not is_alive:
        st = "failed"
    elif age > STALL:
        st = "stalled"
    else:
        st = "running"
    sigs = call_sigs(pilot / "log" / f"{role}.log")
    _, files, blocked = board_view(pilot)
    return {
        "role": role,
        "status": st,
        "pid": pid,
        "pid_alive": is_alive,
        "etimes": etimes(pid) if is_alive else -1,
        "beat": beat,
        "beat_age": round(age, 1),
        "seq": int(meta.get("seq") or 0),
        "attempts": int(meta.get("attempts") or 0),
        "eval_exit": meta.get("eval_exit"),
        "log_complete": lg["complete"],
        "log_error": lg["error"],
        "log_bytes": lg["bytes"],
        "out_lines": out_lines(pilot / "out" / f"{role}.out"),
        "repeat_run": repeat_run(sigs),
        "calls_tail": sigs,
        "out_of_scope": out_of_scope(pilot, files),
        "blocked_deps": blocked,
    }


def watch_lock(pilot: Path):
    """One lock for watch.jsonl and watch.cursor."""
    return (pilot / "watch.lock").open("a+")


def _watch_append(pilot: Path, event: dict) -> int:
    path = pilot / "watch.jsonl"
    seq = 0
    if path.exists():
        try:
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - 2000))
                for line in f.read().decode("utf-8", "replace").splitlines():
                    if line.strip():
                        seq = int(json.loads(line).get("seq") or seq)
        except Exception:
            pass
    event = {"seq": seq + 1, "at": round(time.time(), 3), **event}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")
    return event["seq"]


def watch_append(pilot: Path, event: dict) -> int:
    with watch_lock(pilot) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        return _watch_append(pilot, event)


def cmd_watch(pilot: Path, sev: str, role: str, code: str, evidence: str) -> int:
    """Write one watchdog finding. Deduped on role+code. High also raises ALERT."""
    emitted = None
    with watch_lock(pilot) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        path = pilot / "watch.jsonl"
        if path.exists():
            for line in path.read_text(errors="replace").splitlines():
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if ev.get("kind") == "watch" and ev.get("role") == role and ev.get("code") == code:
                    print(f"STEP skip watch duplicate {role} {code}")
                    return 0
        try:
            ev_in = json.loads(evidence) if evidence else {}
        except Exception:
            ev_in = {}
        if not isinstance(ev_in, dict):
            ev_in = {}
        _watch_append(pilot, {"kind": "watch", "sev": sev, "role": role, "code": code,
                              "evidence": ev_in})
        if sev == "high":
            save(pilot / "ALERT", {"at": round(time.time(), 3), "role": role, "code": code})
        emitted = {"sev": sev, "role": role, "code": code, "evidence": ev_in}
    if emitted is not None:
        hubclient.send_event(pilot, "watch.finding", "w", emitted)
    print(f"STEP ok watch {sev} {role} {code}")
    return 0


def cmd_check(pilot: Path) -> int:
    fired = []
    worst = 0
    for role in ROLES:
        s = state(pilot, role)
        save(pilot / "facts" / f"{role}.json", s)
        prev_f = load(pilot / "facts" / f"{role}.prev.json")
        sig = (s["status"], s["seq"], s["out_lines"])
        if sig != (prev_f.get("status"), prev_f.get("seq"), prev_f.get("out_lines")):
            save(pilot / "facts" / f"{role}.prev.json", {"status": s["status"], "seq": s["seq"],
                                                        "out_lines": s["out_lines"]})
            sev = "high" if s["status"] in {"failed", "stalled"} else "low"
            watch_append(pilot, {"kind": "check", "role": role, "sev": sev, "code": s["status"],
                                 "evidence": {k: s[k] for k in ("pid_alive", "beat_age", "seq",
                                                               "out_lines", "eval_exit")}})
            hubclient.send_event(pilot, "watch.check", "w", {
                "role": role, "sev": sev, "code": s["status"],
                "beat_age": s["beat_age"], "seq": s["seq"],
                "out_lines": s["out_lines"], "eval_exit": s["eval_exit"],
            })
            fired.append(f"WATCH {sev} {role} {s['status']} age={s['beat_age']}s seq={s['seq']}")
        if s["status"] == "failed":
            worst = 2
        elif s["status"] == "stalled" and worst < 1:
            worst = 1
    if worst:
        save(pilot / "ALERT", {"at": round(time.time(), 3), "roles": fired})
    for line in fired:
        print(line)
    if not fired:
        print("STEP ok check")
    return worst


def cmd_unread(pilot: Path) -> int:
    with watch_lock(pilot) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        path = pilot / "watch.jsonl"
        cur_p = pilot / "watch.cursor"
        cursor = 0
        if cur_p.exists():
            try:
                cursor = int(cur_p.read_text().strip() or 0)
            except Exception:
                cursor = 0
        last = cursor
        if path.exists():
            for line in path.read_text(errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                if int(ev.get("seq") or 0) > cursor:
                    print(f"#{ev.get('seq')} {ev.get('sev')} {ev.get('role')} {ev.get('code')} "
                          f"{json.dumps(ev.get('evidence') or {})}")
                    last = max(last, int(ev.get("seq") or 0))
        cur_p.write_text(str(last) + "\n")
    if last == cursor:
        print("STEP ok unread none")
    return 0


def cmd_wait(pilot: Path, secs: int) -> int:
    secs = max(5, min(int(secs), WAIT_CAP))
    deadline = time.time() + secs
    while True:
        sts = [state(pilot, r) for r in ROLES]
        if all(s["status"] in {"done", "failed"} for s in sts):
            for s in sts:
                print(f"{s['role']} {s['status']} rows={s['out_lines']} eval={s['eval_exit']}")
            return 2 if any(s["status"] == "failed" for s in sts) else 0
        if time.time() >= deadline:
            for s in sts:
                print(f"{s['role']} {s['status']} age={s['beat_age']}s rows={s['out_lines']}")
            return 3
        time.sleep(10)


def edit_meta(p: Path, changes) -> dict:
    """Lock the read-modify-write; two status calls cannot share a temp file."""
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.with_suffix(".lock").open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        meta = load(p)
        meta.update(changes(meta) if callable(changes) else changes)
        save(p, meta)
        return meta


def cmd_beat(pilot: Path, role: str) -> int:
    p = pilot / "meta" / f"{role}.json"
    meta = edit_meta(p, lambda m: {
        "role": role,
        "seq": int(m.get("seq") or 0) + 1,
        "beat": time.time(),
        "status": m.get("status") or "running",
    })
    hubclient.send_event(pilot, "worker.beat", role,
                         {"seq": meta["seq"], "beat": meta["beat"]})
    print(f"STEP ok beat {role} seq={meta['seq']}")
    return 0


def cmd_done(pilot: Path, role: str, code: str) -> int:
    p = pilot / "meta" / f"{role}.json"
    try:
        ec = int(code)
    except ValueError:
        ec = None
    meta = edit_meta(p, {"role": role, "beat": time.time(), "status": "done",
                         "done": time.time(), "eval_exit": ec})
    hubclient.send_event(pilot, "worker.done", role,
                         {"eval_exit": meta["eval_exit"], "done": meta["done"]})
    print(f"STEP ok done {role} eval_exit={meta['eval_exit']}")
    return 0


def main() -> int:
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        return 2
    pilot = Path(a[0]).resolve()
    if "--beat" in a:
        return cmd_beat(pilot, a[a.index("--beat") + 1])
    if "--done" in a:
        i = a.index("--done")
        return cmd_done(pilot, a[i + 1], a[i + 2] if len(a) > i + 2 else "none")
    if "--check" in a:
        return cmd_check(pilot)
    if "--watch" in a:
        i = a.index("--watch")
        sev = a[i + 1]
        role = a[i + 2]
        code = a[i + 3]
        evidence = a[i + 4] if len(a) > i + 4 else ""
        return cmd_watch(pilot, sev, role, code, evidence)
    if "--unread" in a:
        return cmd_unread(pilot)
    if "--clear-alert" in a:
        (pilot / "ALERT").unlink(missing_ok=True)
        print("STEP ok clear-alert")
        return 0
    if "--wait" in a:
        return cmd_wait(pilot, a[a.index("--wait") + 1])
    sts = [state(pilot, r) for r in ROLES]
    if "--json" in a:
        print(json.dumps(sts, indent=1))
    else:
        for s in sts:
            print(f"{s['role']} {s['status']} pid={s['pid']} alive={s['pid_alive']} "
                  f"age={s['beat_age']}s seq={s['seq']} rows={s['out_lines']} eval={s['eval_exit']}")
    if any(s["status"] == "failed" for s in sts):
        return 2
    if (pilot / "ALERT").exists():
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
