#!/usr/bin/env python3
"""Request or answer an /agt decision through the hub.

  decide.py <pilot> request <kind> [payload-json]
  decide.py <pilot> answer <decision-id> <option> [answered-by]
  decide.py <pilot> list

Permission requests inside the pilot/repo with safe commands auto-approve.
Questions, merges, network, destructive and out-of-scope actions are surfaced.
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
    cmd = a[1]
    actor = os.environ.get("PAIR_ACTOR", "driver")

    if cmd == "request":
        if len(a) < 3:
            print("STEP fail decide request needs a kind")
            return 2
        kind = a[2]
        payload = {}
        if len(a) > 3:
            try:
                payload = json.loads(a[3])
            except Exception:
                payload = {"raw": a[3]}
        if not isinstance(payload, dict):
            payload = {"value": payload}
        payload["kind"] = kind
        reply = hubclient.send(pilot, {"op": "decide", "request": payload, "actor": actor}, timeout=2.0)
        if not reply or not reply.get("ok"):
            print("STEP fail decide hub not running")
            return 1
        if reply.get("status") == "auto":
            print(f"STEP ok decide id={reply['decision_id']} kind={kind} status=auto "
                  f"option={reply.get('option')} reason={reply.get('reason')}")
        else:
            print(f"STEP ask decide id={reply['decision_id']} kind={kind} status=ask "
                  f"options={'|'.join(reply.get('options') or [])} reason={reply.get('reason')}")
        return 0

    if cmd == "answer":
        if len(a) < 4:
            print("STEP fail decide answer needs id and option")
            return 2
        did, option = a[2], a[3]
        by = a[4] if len(a) > 4 else "user"
        reply = hubclient.send(pilot, {"op": "decide_answer", "decision_id": did,
                                       "option": option, "answered_by": by}, timeout=2.0)
        if not reply or not reply.get("ok"):
            print("STEP fail decide hub not running")
            return 1
        action = (reply.get("action") or {}).get("name") or "none"
        print(f"STEP ok answer id={reply.get('decision_id')} status={reply.get('status')} "
              f"option={reply.get('option')} action={action}")
        return 0

    if cmd == "list":
        reply = hubclient.send(pilot, {"op": "state"}, timeout=1.0)
        if not reply or not reply.get("ok"):
            print("STEP fail decide hub not running")
            return 1
        state = reply["state"]
        decisions = state.get("decisions") or {}
        for did in state.get("open_decisions") or []:
            d = decisions.get(did) or {}
            print(f"{did} {d.get('kind')} {'|'.join(d.get('options') or [])} {d.get('question') or ''}")
        if not state.get("open_decisions"):
            print("STEP ok decide no open decisions")
        return 0

    print(f"STEP fail decide unknown command {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
