---
name: recall
description: Fast, cheap retrieval from Goose, Claude Code and Codex ACP sessions, past or still running. Use when the user refers to "last time", "the previous session", "what we did before", "yesterday", "earlier", or asks to remember prior context, or to check what another agent session is doing.
---

# recall

Retrieve facts from past Goose, Claude Code and Codex ACP sessions without
pulling whole conversations into context: a lookup returns ~100-600 tokens of
exactly what was asked for.

Script lives at `/home/kevin/src/reel/tools/recall/recall.py`. Run it from that directory,
or use the full path (always with `python3 -B` so no bytecode is written into the repo). Every subcommand has `--help`.

## Commands

| | Goose | Claude Code | Codex ACP |
|---|---|---|---|
| List sessions | `recent` | `claude-recent` | `codex-recent` |
| Keyword search | `search Q` | `claude-search Q` | `codex-search Q` |
| Tail one session | `show ID` | `claude-live T` | `codex-live T` |
| Reasoning only | `show ID --kind thinking` | `claude-thinking` | `codex-thinking` |
| Session details | `recent` | `claude-pid T` | `codex-pid T` |
| Source | `~/.local/share/goose/sessions/sessions.db` | `~/.claude/projects/<slug>/*.jsonl` | `~/.codex/sessions/<yyyy>/<mm>/<dd>/rollout-*.jsonl` |
| Index in `~/.local/share/goose/` | `recall-index.db` | `recall-claude-index.db` | `recall-codex-index.db` |
| Index builder | `build_index.py` | `build_claude_index.py` | `build_codex_index.py` |

The prefixed variants follow the Goose pattern; **Shared flags** says which
flags each takes. Recommended flow:

1. `recent` to find candidate sessions (cheap, always first if vague).
2. `show <id>` on the most likely one to get the actual content.
3. `search "terms"` only if `recent` didn't surface the right session.

Never call all three; one or two is usually enough. Goose's `recent` also
lists sessions it hosts over ACP, but Goose may not record a turn until it
ends, so tail a running Claude Code or Codex agent with its `*-live` command.

## Goose: recent, search, show

```bash
python3 -B /home/kevin/src/reel/tools/recall/recall.py recent -l 10
python3 -B /home/kevin/src/reel/tools/recall/recall.py recent -l 5 --within 45           # updated in the last 45 min
python3 -B /home/kevin/src/reel/tools/recall/recall.py recent -l 3 --exclude 20261207_59 # skip this session (repeatable)
python3 -B /home/kevin/src/reel/tools/recall/recall.py search "bunker film"
python3 -B /home/kevin/src/reel/tools/recall/recall.py search '"dash cam"' -l 5          # quoted phrase
python3 -B /home/kevin/src/reel/tools/recall/recall.py search "seat_margin" --kind tool  # only tool calls/output
python3 -B /home/kevin/src/reel/tools/recall/recall.py show 20261207_10 -n 12
python3 -B /home/kevin/src/reel/tools/recall/recall.py show 20261208_23 -n 4 --kind text --width 3000 --budget 12000  # whole messages
```

`recent` prints id, name, age, message count and working dir (~90 tokens for
5). It lists the most recently *touched* sessions, which may all be from this
same moment, so use `--within` when the user says "active".

`search` returns matching sessions with bracketed snippets (~500 tokens for 4
sessions). Bare terms are combined with OR and stemmed, and `AND`/`OR`/`NOT`/
`NEAR` are ignored rather than treated as operators, so prefer a few specific
nouns from the user's question over a sentence. Hits are labelled `[assistant]`
or `[user]` (prose), `[assistant/think]` (reasoning), `[assistant/tool]` (a
tool call) and `[user/tool]` (its output).

`show` prints one session's last N blocks, one line each, newest last, with the
same labels and without turn-context noise; use it once you know the session
id. Its header tallies kinds over the messages scanned (at most `--scan`,
default 5000), e.g. `[text:1  tool:265] over last 400 msgs`, so you can see at
a glance that an agent is working rather than stuck.

## Shared flags

| Flag | On | Default | Meaning |
|---|---|---|---|
| `-l N` | `recent`, `search` and prefixed forms | 10 for lists, 8 for searches | sessions listed, or total hits |
| `-n N` | `show`, `*-live`, `*-thinking` | 12, 6, 10 | blocks shown, newest last |
| `--kind K` | `search`, `show`, `claude-search`, `codex-search` | every kind; `thinking` for `claude-search` | `text`, `thinking`, `tool` or `all`; repeat or comma-separate |
| `--width N` | `show`, `*-live`, `*-thinking` | 200 | chars per line; raise it with `--budget` to read whole messages |
| `--budget N` | every subcommand, before or after its name | 4000 (~1000 tokens) | output cap, >= 1, truncation notice included |
| `--within MIN` | `recent`, `*-recent` | off | updated (Goose) or transcript modified in the last MIN minutes |
| `--since TS` | `search`, `*-search` | off | only hits at or after Unix time TS, in seconds |
| `--per-session N` | `search`, `*-search` | 4 | hits shown per session |
| `--after CURSOR` | `show`, `claude-live`, `codex-live` | off | only blocks newer than this cursor, plus the next cursor |
| `--json` | `recent`, `show`, `claude-recent`, `claude-live`, `codex-recent`, `codex-live` | off | structured output (schema below) |

## JSON output and cursors

Add `--json` to `recent`, `show`, `claude-recent`, `claude-live`,
`codex-recent` or `codex-live`. Without it, text output is unchanged.

Each command prints one JSON object:

| Command | Object |
|---|---|
| `recent` | `{"sessions": [{"id", "name", "age_minutes", "messages", "working_dir"}]}` |
| `claude-recent` | `{"sessions": [{"session_id", "name", "pid", "status", "waiting_for", "cwd", "transcript", "mtime_ns", "age_minutes", "messages"}]}` |
| `codex-recent` | `{"sessions": [{"session_id", "name", "cwd", "model", "originator", "transcript", "mtime_ns", "age_minutes", "messages"}]}` |
| `show` | `{"session": {"id", "name", "updated", "working_dir"}, "blocks", "tally", "scanned", "cursor", "last"}` |
| `claude-live` | `{"session": {"session_id", "pid", "name", "status", "waiting_for", "cwd", "transcript"}, "blocks", "tally", "lines", "cursor", "reset"}` |
| `codex-live` | `{"session": {"session_id", "name", "model", "originator", "cwd", "transcript"}, "blocks", "tally", "lines", "cursor", "reset"}` |

Every `blocks` entry is `{"at": "HH:MM:SS", "ts": epoch, "role", "kind", "label", "text"}`
where `kind` is `text`, `thinking` or `tool` and `label` is the bracketed
role used by text output. `tally` counts kinds over the blocks returned.
`show` also returns `last`: `{"role", "kinds", "ts"}` for the newest message
in the whole session, which is how a caller tells whether a turn is still open.

`cursor` is what `--after` takes next: a Goose message rowid for `show`, a
byte offset in the transcript for `claude-live` and `codex-live`. With
`--after`, only newer blocks are returned and the `-n` clip is not applied;
`scanned` (Goose) or `lines` (Claude, Codex) counts what was read. A cursor
past a truncated transcript restarts at byte 0 and sets `"reset": true`.

```bash
python3 -B /home/kevin/src/reel/tools/recall/recall.py show 20261214_40 --json
python3 -B /home/kevin/src/reel/tools/recall/recall.py show 20261214_40 --after 412 --json      # newer messages only
python3 -B /home/kevin/src/reel/tools/recall/recall.py claude-live 20261214_35 --after 81920 --json
python3 -B /home/kevin/src/reel/tools/recall/recall.py codex-live 20261214_34 --after 1048576 --json
```

## Claude Code and Codex ACP

```bash
python3 -B /home/kevin/src/reel/tools/recall/recall.py claude-recent -l 5 --within 30     # or codex-recent
python3 -B /home/kevin/src/reel/tools/recall/recall.py claude-search renderer --kind all -l 5  # default: thinking only
python3 -B /home/kevin/src/reel/tools/recall/recall.py claude-live 4613 -n 6 --width 300  # by PID; newest blocks last
python3 -B /home/kevin/src/reel/tools/recall/recall.py codex-live 20261212_25 -n 6        # by Goose session id
python3 -B /home/kevin/src/reel/tools/recall/recall.py codex-thinking -n 5 --session 01a26ca4
```

- Claude targets (`T` above, or `--session T` on `*-thinking`) are a PID, a
  full session UUID (`cc:` optional), or a Goose session id such as
  `20261214_35`. A Goose id resolves through the same start-time rule as
  Codex: the `~/.claude/sessions/*.json` record whose `startedAt` is nearest
  Goose's `created_at`, within 120 s. Partial UUIDs don't resolve.
- Codex targets are a rollout UUID or unique prefix (`cx:` optional; lengthen
  it if ambiguous), a Goose session id (the rollout whose local filename stamp
  is nearest Goose's UTC `created_at`, within 120 s), a rollout filename
  fragment, or a thread-name substring.
- `*-live` needs no index. It parses the complete lines in the last 256 KiB
  (Claude) or 1 MiB (Codex) of the live file, even mid-write. Codex commentary
  and final answers both show as `text`.
- `*-pid` prints UUID, name, cwd, transcript path, size, mtime and indexed
  tally, plus pid and status (Claude) or `cx:` id, model and originator (Codex).
- `*-recent` shows pid and live status for Claude, but only for sessions whose
  `~/.claude/sessions/*.json` record the builder has seen; other transcripts
  are still searchable. Codex shows model and originator and includes raw
  `codex_exec` and `codex-tui` rollouts, not just ACP ones.
- Most Codex reasoning is encrypted (`encrypted_content`) with an empty summary
  and is **not** indexed; only readable summaries (often just a bold title)
  show as `thinking`. Empty `codex-thinking` output is normal; use `codex-live`
  for the observable trail.

## Indexes and refreshing

Each builder reads only its own source and writes only its own index. Bodies
are clipped at build time (thinking 800 chars, tool call 500, tool output 600,
prose whole); `show` and `*-live` read the source, clipped only by `--width`.
`search`, `*-search`, `*-thinking` and `*-recent` refresh their index first
when its source has changed, at most once every 5 minutes, so a burst of
searches pays once. Goose rebuilds fully (~10 s) when `sessions.db` has
messages past the index's high-water mark; Claude and Codex read only complete
lines after each file's stored byte offset, deferring a half-written last line.
A failed refresh falls back to the existing index with a stderr note.

**Indexed results can therefore trail a live session by up to ~5 minutes.**
For what a session is doing now, use `show` or `*-live`, which (like `recent`)
read the source directly.

A missing or older-schema index is never used silently: `search` exits with a
`build_index.py` hint and the indexed Claude and Codex commands exit 2 with a
builder hint (`*-live` and `*-pid` still work). Builders write a temp DB and
swap it in atomically, so they are safe to run in the background:

```bash
python3 -B /home/kevin/src/reel/tools/recall/build_index.py         # Goose: always a full rebuild
python3 -B /home/kevin/src/reel/tools/recall/build_claude_index.py  # incremental; --full re-reads from byte 0
python3 -B /home/kevin/src/reel/tools/recall/build_codex_index.py   # same; either takes --db PATH (recall.py reads only the default)
```

## Safety

Nothing here can modify conversation history. `sessions.db` is only opened
`mode=ro` (the Goose builder adds `PRAGMA query_only=1`); Claude commands never
open it and Codex lookups read it only to resolve a Goose session id. All
transcripts and metadata files are opened `"rb"`. The only writes are the three
indexes, their temp build files and the refresh stamps. The Claude and Codex
builders skip corrupt complete lines with a stderr warning and index one copy
of a duplicated transcript, the same copy `*-live` reads.
