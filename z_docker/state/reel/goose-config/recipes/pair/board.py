#!/usr/bin/env python3
"""Board: the single dispatch table. One writer at a time, under flock.

  board.py init <pilot> --eval CMD [--files f1 f2 ...]
  board.py set  <pilot> <ticket> <status>
  board.py show <pilot> [--json]
  board.py claims <pilot> <worker>
  board.py check <pilot>

Status: draft | ready | waiting | running | done | failed.
No files given => harness mode: both workers get "-" and run the same eval.
"""
import fcntl
import json
import os
import sys
import tempfile
from pathlib import Path

COLS = ["ticket", "files", "worker", "status", "deps", "eval"]
VALID = {"draft", "ready", "waiting", "running", "done", "failed"}
TERMINAL = {"done", "failed"}


def parse(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) != len(COLS):
            continue
        if cells[0] == "ticket" or set(cells[0]) <= set("-: "):
            continue
        rows.append(dict(zip(COLS, cells)))
    return rows


def render(rows: list[dict]) -> str:
    out = ["# board", "", "| " + " | ".join(COLS) + " |", "|" + "|".join(["---"] * len(COLS)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(r.get(c, "-")) for c in COLS) + " |")
    return "\n".join(out) + "\n"


class Board:
    def __init__(self, pilot: Path):
        self.pilot = pilot
        self.path = pilot / "board.md"
        self.lockpath = pilot / ".board.lock"

    def __enter__(self):
        self._fh = self.lockpath.open("a+")
        fcntl.flock(self._fh, fcntl.LOCK_EX)
        self.rows = parse(self.path.read_text()) if self.path.exists() else []
        return self

    def __exit__(self, *exc):
        fcntl.flock(self._fh, fcntl.LOCK_UN)
        self._fh.close()

    def save(self):
        fd, tmp = tempfile.mkstemp(dir=self.pilot, prefix=".board.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(render(self.rows))
        os.replace(tmp, self.path)


def split_files(files: list[str]):
    b, c = files[0::2], files[1::2]
    return b, c


def cmd_init(pilot: Path, files: list[str], eval_cmd: str) -> int:
    files = [f for f in files if f.strip()]
    if len(files) != len(set(files)):
        print("STEP fail board duplicate file in list")
        return 1
    if files:
        b, c = split_files(files)
        rows = [{"ticket": "t-b", "files": ",".join(b), "worker": "b", "status": "ready",
                 "deps": "-", "eval": eval_cmd}]
        if c:
            rows.append({"ticket": "t-c", "files": ",".join(c), "worker": "c", "status": "ready",
                         "deps": "-", "eval": eval_cmd})
        mode = "union"
    else:
        rows = [
            {"ticket": "t-b", "files": "-", "worker": "b", "status": "ready", "deps": "-", "eval": eval_cmd},
            {"ticket": "t-c", "files": "-", "worker": "c", "status": "ready", "deps": "-", "eval": eval_cmd},
        ]
        mode = "delta"
    with Board(pilot) as bd:
        bd.rows = rows
        bd.save()
    (pilot / "mode").write_text(mode + "\n", encoding="utf-8")
    print(f"STEP ok board tickets={len(rows)} mode={mode} "
          f"b={sum(1 for r in rows if r['worker'] == 'b')} c={sum(1 for r in rows if r['worker'] == 'c')}")
    return 0


def cmd_set(pilot: Path, ticket: str, status: str) -> int:
    if status not in VALID:
        print(f"STEP fail board bad status {status}")
        return 1
    with Board(pilot) as bd:
        row = next((r for r in bd.rows if r["ticket"] == ticket), None)
        if row is None:
            print(f"STEP fail board no ticket {ticket}")
            return 1
        if status == "running" and row["status"] == "running":
            print(f"STEP fail board {ticket} already running; not launched twice")
            return 1
        dep = row.get("deps", "-")
        if status in {"ready", "running"} and dep not in {"", "-"}:
            d = next((r for r in bd.rows if r["ticket"] == dep), None)
            if d is None or d["status"] != "done":
                state = "missing" if d is None else d["status"]
                print(f"STEP fail board {ticket} waits on {dep} which is {state}")
                return 1
        row["status"] = status
        bd.save()
    print(f"STEP ok board {ticket} {status}")
    return 0


def cmd_claims(pilot: Path, worker: str) -> int:
    with Board(pilot) as bd:
        rows = [r for r in bd.rows if r["worker"] == worker]
    if not rows:
        print(f"STEP fail board no ticket for {worker}")
        return 1
    for r in rows:
        print(f"{r['ticket']}\t{r['files']}\t{r['status']}")
    return 0


def cmd_check(pilot: Path) -> int:
    with Board(pilot) as bd:
        rows = bd.rows
    bad = []
    seen = {}
    for r in rows:
        if r["status"] not in VALID:
            bad.append(f"{r['ticket']} bad status {r['status']}")
        if r["files"] != "-":
            for f in r["files"].split(","):
                f = f.strip()
                if not f:
                    continue
                if f in seen:
                    bad.append(f"{f} in both {seen[f]} and {r['ticket']}")
                seen[f] = r["ticket"]
        dep = r.get("deps", "-")
        if dep not in {"", "-"} and dep not in {x["ticket"] for x in rows}:
            bad.append(f"{r['ticket']} deps missing {dep}")
    if not rows:
        bad.append("board is empty")
    if bad:
        print("STEP fail board " + "; ".join(bad))
        return 1
    print(f"STEP ok board rows={len(rows)} files={len(seen)}")
    return 0


def main() -> int:
    a = sys.argv[1:]
    if len(a) < 2:
        print(__doc__)
        return 2
    pilot = Path(a[1]).resolve()
    cmd = a[0]
    if cmd == "init":
        files, eval_cmd = [], "-"
        if "--files" in a:
            i = a.index("--files")
            files = [x for x in a[i + 1:] if not x.startswith("--")]
        if "--eval" in a:
            eval_cmd = a[a.index("--eval") + 1]
        return cmd_init(pilot, files, eval_cmd)
    if cmd == "set":
        return cmd_set(pilot, a[2], a[3])
    if cmd == "claims":
        return cmd_claims(pilot, a[2])
    if cmd == "check":
        return cmd_check(pilot)
    if cmd == "show":
        with Board(pilot) as bd:
            if "--json" in a:
                print(json.dumps(bd.rows, indent=1))
            else:
                print(render(bd.rows), end="")
        return 0
    print(f"STEP fail board unknown command {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
