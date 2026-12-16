#!/usr/bin/env python3
"""Subscribe to the /agt hub and print pushed events.

  tick.py <pilot> [--after N] [--wait SECS] [--all]

Default: exit after the first action event. --all keeps the stream open.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hubclient


def main() -> int:
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        return 2
    pilot = Path(a[0]).resolve()
    after = 0
    wait = 240.0
    keep_all = "--all" in a
    explicit_after = "--after" in a
    if explicit_after:
        try:
            after = int(a[a.index("--after") + 1])
        except Exception:
            explicit_after = False
    if "--wait" in a:
        try:
            wait = float(a[a.index("--wait") + 1])
        except Exception:
            pass
    reply = hubclient.send(pilot, {"op": "state"}, timeout=1.0)
    if not reply or not reply.get("ok"):
        print("STEP fail tick hub not running")
        return 1
    if not explicit_after:
        after = int(reply["state"].get("cursor") or 0)
    seen_action = False
    for event in hubclient.subscribe(pilot, after=after, timeout=wait):
        eid = event.get("id")
        etype = event.get("type")
        print(f"EVENT {eid} {etype} {json.dumps(event.get('payload') or {}, separators=(',', ':'))}", flush=True)
        if etype == "action":
            seen_action = True
            if not keep_all:
                print(f"ACTION {(event.get('payload') or {}).get('name')} id={eid}", flush=True)
                break
    if not seen_action:
        print("STEP ok tick no action", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
