#!/usr/bin/env python3
"""Locked I/O contract for /rev.

  contract.py <dir> lock
  contract.py <dir> check-critics
  contract.py <dir> merge
  contract.py <dir> check-final
"""
import json
import sys
from pathlib import Path

HEADER = "line,sev,finding"
SEV = {"blocker", "major", "minor", "info"}
ROLES = ("b", "c", "d")
MAX_ROWS = 20


def fail(msg: str) -> int:
    print(f"STEP fail contract {msg}")
    return 1


def ok(msg: str) -> int:
    print(f"STEP ok contract {msg}")
    return 0


def lines(p: Path) -> list[str]:
    if not p.exists():
        return []
    return [line.rstrip("\n") for line in p.read_text(encoding="utf-8").splitlines()]


def cmd_lock(d: Path) -> int:
    lock = {
        "header": HEADER,
        "roles": list(ROLES),
        "max_rows": MAX_ROWS,
        "sev": sorted(SEV),
        "final_first": "# Revised",
        "final_sections": ["## Changes", "## Draft"],
    }
    (d / "contract.lock").write_text(json.dumps(lock, indent=1) + "\n", encoding="utf-8")
    return ok(f"lock roles={','.join(ROLES)} header={HEADER}")


def load_lock(d: Path) -> dict | None:
    p = d / "contract.lock"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def check_table(raw: list[str], lock: dict) -> tuple[list[tuple[str, str, str]], str]:
    if not raw:
        return [], "empty"
    if raw[0] != lock["header"]:
        return [], "header"
    if len(raw) - 1 > lock["max_rows"]:
        return [], "rows"
    rows = []
    for line in raw[1:]:
        cells = line.split(",")
        if len(cells) != 3:
            return [], "cols"
        ln, sev, finding = cells
        if not ln.isdigit():
            return [], "line"
        if sev not in lock["sev"]:
            return [], "sev"
        if not finding or "," in finding:
            return [], "finding"
        rows.append((ln, sev, finding))
    return rows, "ok"


def cmd_check_critics(d: Path, lock: dict) -> int:
    out = d / "out"
    expected = {f"{r}.out" for r in lock["roles"]}
    actual = {p.name for p in out.glob("*") if p.is_file()} if out.exists() else set()
    extra = actual - expected
    missing = expected - actual
    if extra:
        return fail(f"extra files {','.join(sorted(extra))}")
    if missing:
        return fail(f"missing files {','.join(sorted(missing))}")
    total = 0
    for role in lock["roles"]:
        rows, state = check_table(lines(out / f"{role}.out"), lock)
        if state != "ok":
            return fail(f"{role} {state}")
        total += len(rows)
    return ok(f"critics rows={total}")


def cmd_merge(d: Path, lock: dict) -> int:
    seen: dict[tuple[str, str, str], None] = {}
    for role in lock["roles"]:
        rows, state = check_table(lines(d / "out" / f"{role}.out"), lock)
        if state != "ok":
            return fail(f"{role} {state}")
        for row in rows:
            seen.setdefault(row, None)
    rows = list(seen)
    text = [lock["header"]] + [",".join(row) for row in rows]
    (d / "merged.out").write_text("\n".join(text) + "\n", encoding="utf-8")
    return ok(f"merged unique={len(rows)}")


def cmd_check_final(d: Path, lock: dict) -> int:
    raw = lines(d / "final.md")
    if not raw or raw[0] != lock["final_first"]:
        return fail("final first line")
    for section in lock["final_sections"]:
        if section not in raw:
            return fail(f"final missing {section}")
    last = lock["final_sections"][-1]
    i = raw.index(last)
    if i + 1 >= len(raw) or not any(x.strip() for x in raw[i + 1:]):
        return fail("final empty draft")
    return ok("final shape")


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    cmd, d = sys.argv[1], Path(sys.argv[2]).resolve()
    if cmd == "lock":
        return cmd_lock(d)
    lock = load_lock(d)
    if lock is None:
        return fail("no contract.lock")
    if cmd == "check-critics":
        return cmd_check_critics(d, lock)
    if cmd == "merge":
        return cmd_merge(d, lock)
    if cmd == "check-final":
        return cmd_check_final(d, lock)
    return fail(f"unknown command {cmd}")


if __name__ == "__main__":
    sys.exit(main())
