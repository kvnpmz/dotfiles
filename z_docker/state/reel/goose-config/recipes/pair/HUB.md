# /agt event hub

Local, push-based coordination for `/agt`. Closest-to-Foreman idea without a WebSocket server or a second UI.

## Files

- `hub.py` — background daemon. Owns `pilot/events.jsonl`, reduces it into `pilot/state.json`, and pushes events over `pilot/hub.sock`.
- `hubclient.py` — socket client with file-log fallback.
- `emit.py <pilot> <type> [payload-json]` — driver emits lifecycle events.
- `tick.py <pilot> [--after N] [--wait S] [--all]` — subscribes and prints pushed `EVENT` / `ACTION` lines.
- `decide.py <pilot> request <kind> [payload-json]` — requests a decision. Safe in-scope permissions auto-approve; questions, merges, network, destructive and out-of-scope actions are surfaced.
- `decide.py <pilot> answer <id> <option> [by]` — records an answer and emits any resulting action.

## Hooks

- `status.py --beat` emits `worker.beat`.
- `status.py --done` emits `worker.done` and an `action=run_eval`.
- `status.py --check` emits `watch.check`.
- `status.py --watch` emits `watch.finding` and an action (`resume_worker`, `mark_failed`, `ask_user`, ...).
- `reset.py` stops the hub and clears hub artifacts.

Legacy `watch.jsonl`, `facts/*.json`, board files and `.out` files are unchanged views. If the hub is down, `send_event()` appends directly to `events.jsonl`; `/agt` still works.

## Decision policy

```text
permission + safe command + scope inside pilot/repo -> auto "Allow once"
permission + network/destructive/outside/unknown    -> ask
question                                            -> ask
merge                                               -> ask
```

Only an answered merge with option `Merge` emits `action=merge_ready`.

## Manual smoke test

```bash
D=~/.config/goose/recipes/pair
P=/tmp/agt-hub-test/pilot
mkdir -p "$P"
python3 "$D/hub.py" "$P" start
python3 "$D/tick.py" "$P" --wait 5 &      # in another shell
python3 "$D/emit.py" "$P" worker.launch '{"role":"c"}'
python3 "$D/decide.py" "$P" request merge '{"title":"test"}'
python3 "$D/decide.py" "$P" answer <id> Merge tester
python3 "$D/hub.py" "$P" stop
```
