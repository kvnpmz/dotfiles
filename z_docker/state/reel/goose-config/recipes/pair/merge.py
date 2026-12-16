#!/usr/bin/env python3
"""Merge the worker outputs. Locked shape. Two modes.

  merge.py <pilot>

Reads pilot/brief.locked.md for a line like:
  OUT_COLUMNS: name, dez_ms, nvim_ms        (or: OUT_COLUMNS: none)

Mode comes from pilot/mode (written by board.py init):
  union  files were split between b and c -> merge rows, count shared and unique
  delta  no split, both ran the same harness -> compare numeric columns

Both .out files must be CSV with that exact header when OUT_COLUMNS is set.
Rows that do not match are dropped and counted. A wrong header fails the merge.

Refuses when a worker's recorded brief hash differs from pilot/brief.sha.
Writes pilot/found.out. Exit 1 on a shape error.
"""
import json
import re
import sys
from pathlib import Path

# numeric columns that are labels, not measurements
LABELS = {"line", "row", "page", "index", "id", "#", "no"}


def lines(p: Path) -> list[str]:
    if not p.exists():
        return []
    return [l.rstrip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def out_columns(pilot: Path) -> list[str]:
    for name in ("brief.locked.md", "brief.md"):
        p = pilot / name
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*OUT_COLUMNS:\s*(.+)", line)
            if m:
                raw = m.group(1).strip()
                if raw.lower().strip('"').strip("'") in {"", "none"}:
                    return []
                return [c.strip() for c in raw.split(",") if c.strip()]
    return []


def table(rows: list[str], cols: list[str]) -> tuple[list[list[str]], int, str]:
    if not rows:
        return [], 0, "empty"
    head = [c.strip() for c in rows[0].split(",")]
    if head != cols:
        return [], len(rows), "header"
    good, bad = [], 0
    for r in rows[1:]:
        cells = [c.strip() for c in r.split(",")]
        if len(cells) == len(cols):
            good.append(cells)
        else:
            bad += 1
    return good, bad, "ok"


def sha_ok(pilot: Path) -> str:
    sha_p = pilot / "brief.sha"
    if not sha_p.exists():
        return "no brief.sha"
    want = sha_p.read_text().strip()
    bad = []
    seen = 0
    for role in ("b", "c"):
        m_p = pilot / "meta" / f"{role}.json"
        if not m_p.exists():
            continue
        seen += 1
        got = json.loads(m_p.read_text()).get("brief_sha") or ""
        if got != want:
            bad.append(f"{role} read {got[:12] or 'nothing'}")
    if bad:
        return "sha mismatch: frozen " + want[:12] + ", " + "; ".join(bad)
    return "" if seen else "no meta"


def main() -> int:
    pilot = Path(sys.argv[1]).resolve()
    cols = out_columns(pilot)
    mode = (pilot / "mode").read_text().strip() if (pilot / "mode").exists() else "union"
    sha_problem = sha_ok(pilot)
    if sha_problem.startswith("sha mismatch"):
        print(f"STEP fail merge {sha_problem}")
        return 1

    b_raw, c_raw = lines(pilot / "out" / "b.out"), lines(pilot / "out" / "c.out")
    out = pilot / "found.out"
    text = [f"mode={mode}"]

    if not cols:
        a, b = set(b_raw), set(c_raw)
        text[0] = "mode=lines"
        text += [f"rows_b={len(b_raw)} rows_c={len(c_raw)} shared={len(a & b)} unique={len(a | b)}"]
        text += ["--- b ---"] + b_raw + ["--- c ---"] + c_raw
        out.write_text("\n".join(text) + "\n", encoding="utf-8")
        print(f"mode=lines rows_b={len(b_raw)} rows_c={len(c_raw)} shared={len(a & b)} unique={len(a | b)}")
        print(f"out={out}")
        return 0

    b_rows, b_bad, b_state = table(b_raw, cols)
    c_rows, c_bad, c_state = table(c_raw, cols)
    if "header" in (b_state, c_state):
        which = [r for r, st in (("b", b_state), ("c", c_state)) if st == "header"]
        print(f"STEP fail merge shape cols={cols} bad_header={','.join(which)} "
              f"b_bad={b_bad} c_bad={c_bad}")
        print(f"STEP fail merge header must be exactly: {','.join(cols)}")
        return 1
    if not b_rows and not c_rows:
        text += ["empty=yes rows_b=0 rows_c=0", "nothing found by either worker"]
        out.write_text("\n".join(text) + "\n", encoding="utf-8")
        print("mode=empty rows_b=0 rows_c=0 empty=yes")
        print(f"out={out}")
        return 0

    if mode == "delta":
        key = cols[0]
        cmap = {r[0]: r for r in c_rows}
        worst = (0.0, "", "")
        compared = 0
        pairs = 0
        num_idx = [i for i, c in enumerate(cols) if i > 0 and c.lower() not in LABELS]
        for rb in b_rows:
            rc = cmap.get(rb[0])
            if not rc:
                continue
            compared += 1
            for i in num_idx:
                try:
                    x, y = float(rb[i]), float(rc[i])
                except ValueError:
                    continue
                pairs += 1
                mid = (abs(x) + abs(y)) / 2 or 1.0
                pct = abs(x - y) / mid * 100.0
                if pct > worst[0]:
                    worst = (pct, f"{rb[0]}:{cols[i]}", f"{x} vs {y}")
        gap = f"{worst[0]:.1f}%" if pairs else "n/a"
        text += [f"rows_b={len(b_rows)} rows_c={len(c_rows)} dropped={b_bad + c_bad} "
                 f"compared={compared} numeric_pairs={pairs} max_gap={gap}"]
        text += [f"max_gap_at={worst[1]} ({worst[2]})"] if pairs else []
        text += ["--- b ---", ",".join(cols)] + [",".join(r) for r in b_rows]
        text += ["--- c ---", ",".join(cols)] + [",".join(r) for r in c_rows]
        out.write_text("\n".join(text) + "\n", encoding="utf-8")
        print(f"mode=delta rows_b={len(b_rows)} rows_c={len(c_rows)} dropped={b_bad + c_bad} "
              f"compared={compared} numeric_pairs={pairs} max_gap={gap}")
        print(f"out={out}")
        return 0

    seen: dict[tuple, list[str]] = {}
    dup = 0
    for row in b_rows + c_rows:
        k = tuple(row)
        if k in seen:
            dup += 1
        seen[k] = row
    merged = list(seen.values())
    text += [f"rows_b={len(b_rows)} rows_c={len(c_rows)} dropped={b_bad + c_bad} "
             f"unique={len(merged)} duplicate_rows={dup}"]
    text += ["--- b ---", ",".join(cols)] + [",".join(r) for r in b_rows]
    text += ["--- c ---", ",".join(cols)] + [",".join(r) for r in c_rows]
    text += ["--- union ---", ",".join(cols)] + [",".join(r) for r in merged]
    out.write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"mode=union rows_b={len(b_rows)} rows_c={len(c_rows)} dropped={b_bad + c_bad} "
          f"unique={len(merged)} dup={dup}")
    print(f"out={out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
