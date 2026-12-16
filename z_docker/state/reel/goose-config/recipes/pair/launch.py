#!/usr/bin/env python3
"""Idempotent worker launch. One worker per role, never two.

  launch.py <pilot> <role> [--repo R] [--resume --note "..."] [--dry-run]

Refuses when the recorded worker is alive with a fresh beat for the same brief.
Writes pilot/meta/<role>.json, appends pilot/log/<role>.log, touches run.active.
Prints the pid (and STEP already running when it refuses to start a second one).
"""
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

WORKER = os.environ.get("PAIR_WORKER", str(Path.home() / ".config/goose/recipes/pair/worker.yaml"))
BEAT_FRESH = 120.0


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


def load_meta(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def save_meta(p: Path, m: dict, merge: bool = False) -> None:
    """Same lock as status.py. merge=True re-reads under the lock."""
    p.parent.mkdir(parents=True, exist_ok=True)
    lock = p.with_suffix(".lock")
    with lock.open("a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        if merge:
            cur = load_meta(p)
            cur.update(m)
            m = cur
        tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(m, indent=1))
        os.replace(tmp, p)


def session_id(name: str) -> str:
    db = Path.home() / ".local/share/goose/sessions/sessions.db"
    for _ in range(12):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            row = con.execute(
                "select id from sessions where name=? order by created_at desc limit 1", (name,)
            ).fetchone()
            con.close()
            if row:
                return row[0]
        except Exception:
            pass
        time.sleep(1)
    return ""


def main() -> int:
    a = sys.argv[1:]
    if len(a) < 2:
        print(__doc__)
        return 2
    pilot = Path(a[0]).resolve()
    role = a[1]
    dry = "--dry-run" in a
    resume = "--resume" in a
    repo = a[a.index("--repo") + 1] if "--repo" in a else str(pilot.parent)
    note = a[a.index("--note") + 1] if "--note" in a else ""
    if not (pilot / "brief.sha").exists():
        print(f"STEP fail launch no brief.sha in {pilot}; freeze the brief first")
        return 1
    brief_sha = (pilot / "brief.sha").read_text().strip()
    if not brief_sha:
        print("STEP fail launch empty brief.sha")
        return 1
    meta_p = pilot / "meta" / f"{role}.json"
    log_p = pilot / "log" / f"{role}.log"
    watchdog = os.environ.get("PAIR_WATCHDOG", str(Path.home() / ".config/goose/recipes/pair/watchdog.yaml"))
    for d in ("out", "meta", "log", "facts"):
        (pilot / d).mkdir(parents=True, exist_ok=True)

    # One launcher per role at a time: check and spawn under one lock, so two
    # concurrent calls cannot both see "no worker" and start two.
    lock_fh = (pilot / f".launch.{role}.lock").open("a+")
    fcntl.flock(lock_fh, fcntl.LOCK_EX)
    try:
        return launch_locked(pilot, role, dry, resume, repo, note, brief_sha,
                             meta_p, log_p, watchdog, a)
    finally:
        fcntl.flock(lock_fh, fcntl.LOCK_UN)
        lock_fh.close()


def launch_locked(pilot, role, dry, resume, repo, note, brief_sha,
                  meta_p, log_p, watchdog, a) -> int:
    meta = load_meta(meta_p)

    if resume:
        if role == "w":
            print("STEP fail launch the watchdog never takes a resume; it is read-only")
            return 1
        sid = meta.get("session_id") or ""
        if not sid:
            print(f"STEP fail launch no session_id for {role}; cannot resume")
            return 1
        age = time.time() - float(meta.get("beat") or 0)
        if alive(int(meta.get("pid") or 0)) and age < BEAT_FRESH:
            print(f"STEP fail launch {role} is still running pid={meta['pid']} age={age:.0f}s; "
                  f"do not resume a live worker")
            return 1
        cmd = ["goose", "run", "--resume", "--session-id", sid, "-t", note,
               "--quiet", "--output-format", "stream-json"]
        if dry:
            print("DRY " + " ".join(cmd))
            return 0
        with log_p.open("ab") as f:
            proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        upd = {"pid": proc.pid, "beat": time.time(), "status": "running",
               "attempts": int(meta.get("attempts") or 0) + 1, "resumed": time.time()}
        meta.update(upd)
        save_meta(meta_p, upd, merge=True)
        (pilot / "run.active").touch()
        print(f"STEP ok launch resume role={role} pid={proc.pid} attempt={meta['attempts']}")
        return 0

    if role == "w":
        age = time.time() - float(meta.get("beat") or 0)
        if alive(int(meta.get("pid") or 0)) and age < 300:
            print(f"STEP already running role=w pid={meta['pid']} age={age:.0f}s")
            return 0
        cycles = a[a.index("--cycles") + 1] if "--cycles" in a else "4"
        stall = a[a.index("--stall") + 1] if "--stall" in a else os.environ.get("PAIR_STALL", "360")
        name = f"agt-w-{int(time.time())}"
        cmd = ["goose", "run", "--recipe", watchdog,
               "--params", f"project={pilot}", "--params", f"cycles={cycles}",
               "--params", f"stall={stall}", "--name", name,
               "--max-turns", "200", "--quiet", "--output-format", "stream-json"]
        if dry:
            print("DRY " + " ".join(cmd))
            return 0
        with log_p.open("wb") as f:
            proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        save_meta(meta_p, {"role": "w", "pid": proc.pid, "name": name, "started": time.time(),
                           "beat": time.time(), "cycles": int(cycles), "status": "running"})
        (pilot / "run.active").touch()
        print(f"STEP ok launch role=w pid={proc.pid} name={name} cycles={cycles}")
        return 0

    age = time.time() - float(meta.get("beat") or 0)
    if meta.get("brief_sha") == brief_sha and alive(int(meta.get("pid") or 0)) and age < BEAT_FRESH:
        print(f"STEP already running role={role} pid={meta['pid']} age={age:.0f}s")
        return 0

    name = f"agt-{role}-{int(time.time())}"
    cmd = [
        "goose", "run", "--recipe", WORKER,
        "--params", f"project={pilot}",
        "--params", f"role={role}",
        "--params", f"out_file={pilot / 'out' / (role + '.out')}",
        "--params", f"brief_file={pilot / 'brief.locked.md'}",
        "--params", f"repo={repo}",
        "--name", name,
        "--max-turns", os.environ.get("PAIR_MAX_TURNS", "200"),
        "--quiet", "--output-format", "stream-json",
    ]
    if dry:
        print("DRY " + " ".join(cmd))
        return 0

    with log_p.open("wb") as f:
        proc = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)

    meta = {
        "role": role,
        "pid": proc.pid,
        "name": name,
        "session_id": "",
        "brief_sha": brief_sha,
        "repo": repo,
        "started": time.time(),
        "beat": time.time(),
        "seq": 0,
        "attempts": 1,
        "status": "starting",
        "eval_exit": None,
    }
    save_meta(meta_p, meta)
    (pilot / "run.active").touch()
    sid = session_id(name)
    if sid:
        meta["session_id"] = sid
        save_meta(meta_p, {"session_id": sid}, merge=True)
    print(f"STEP ok launch role={role} pid={proc.pid} name={name} session={sid or 'pending'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
