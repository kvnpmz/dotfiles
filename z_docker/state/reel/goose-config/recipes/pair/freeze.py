#!/usr/bin/env python3
"""Freeze the brief: brief.md -> brief.locked.md + brief.sha. Refuse to re-freeze."""
import hashlib
import sys
from pathlib import Path


def main() -> int:
    pilot = Path(sys.argv[1]).resolve()
    src = pilot / "brief.md"
    locked = pilot / "brief.locked.md"
    if not src.exists():
        print(f"STEP fail freeze missing {src}")
        return 1
    data = src.read_bytes()
    text = data.decode("utf-8", "replace")
    if len(text.strip()) < 20:
        print("STEP fail freeze brief is empty")
        return 1
    if "replace this line with the task sentence" in text:
        print("STEP fail freeze TASK is still the template placeholder")
        return 1
    if not any(l.strip().upper().startswith("TASK:") for l in text.splitlines()):
        print("STEP fail freeze brief has no TASK: line")
        return 1
    digest = hashlib.sha256(data).hexdigest()
    if locked.exists():
        if hashlib.sha256(locked.read_bytes()).hexdigest() == digest:
            print(f"STEP ok freeze unchanged sha={digest[:12]}")
            return 0
        print("STEP fail freeze already locked with other bytes; edit brief.md before freeze only")
        return 1
    locked.write_bytes(data)
    (pilot / "brief.sha").write_text(digest + "\n", encoding="utf-8")
    print(f"STEP ok freeze sha={digest[:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
