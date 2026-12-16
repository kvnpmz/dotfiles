#!/usr/bin/env python3
"""Clear one pilot dir for a fresh run. Recipe-owned paths only.

  reset.py <pilot> [--force]

Refuses when run.active exists or a worker/watchdog is still alive.
Removes out/ meta/ log/ facts/ watch.jsonl watch.cursor ALERT run.active
brief.sha brief.locked.md. Keeps brief.md and anything else.
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import hubclient
except Exception:
    hubclient = None

DIRS = ["out", "meta", "log", "facts"]
FILES = ["watch.jsonl", "watch.cursor", "ALERT", "run.active", "brief.sha", "brief.locked.md",
         "mode", "events.jsonl", "events.lock", "state.json", "hub.pid", "hub.sock"]
FRESH = 120.0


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


def live(pilot: Path) -> list[str]:
    out = []
    for role in ("b", "c", "w"):
        p = pilot / "meta" / f"{role}.json"
        if not p.exists():
            continue
        try:
            m = json.loads(p.read_text())
        except Exception:
            continue
        pid = int(m.get("pid") or 0)
        age = time.time() - float(m.get("beat") or 0)
        if alive(pid) and age < FRESH:
            out.append(f"{role} pid={pid} age={age:.0f}s")
    return out


def main() -> int:
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        return 2
    pilot = Path(a[0]).resolve()
    force = "--force" in a
    if pilot.name != "pilot" and not force:
        print(f"STEP fail reset {pilot} does not end in /pilot; use --force to override")
        return 1
    if (pilot / "run.active").exists() and not force:
        print("STEP fail reset run.active exists; a run may still be in progress")
        return 1
    running = live(pilot)
    if running and not force:
        print("STEP fail reset still alive: " + ", ".join(running))
        return 1
    if hubclient is not None:
        hubclient.send(pilot, {"op": "shutdown"}, timeout=0.5)
    removed = []
    for d in DIRS:
        p = pilot / d
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)
            removed.append(d + "/")
    for f in FILES:
        p = pilot / f
        if p.exists():
            p.unlink(missing_ok=True)
            removed.append(f)
    tail = f" ({', '.join(removed)})" if removed else " (already clean)"
    print(f"STEP ok reset{tail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
