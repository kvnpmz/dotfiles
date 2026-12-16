#!/usr/bin/env python3
"""Push one named event into the /agt hub.

  emit.py <pilot> <type> [payload-json]

Falls back to the local event log if the hub is not running.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hubclient


def main() -> int:
    a = sys.argv[1:]
    if len(a) < 2:
        print(__doc__)
        return 2
    pilot = Path(a[0]).resolve()
    type_ = a[1]
    payload = {}
    if len(a) > 2:
        try:
            payload = json.loads(a[2])
        except Exception:
            payload = {"raw": a[2]}
    if not isinstance(payload, dict):
        payload = {"value": payload}
    actor = os.environ.get("PAIR_ACTOR", "router")
    eid = hubclient.send_event(pilot, type_, actor, payload)
    print(f"STEP ok emit id={eid} type={type_}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
