# Goose speech layer

Cleans up (or translates) Goose dictation before it reaches the chat box.

```
mic -> Goose -> speech layer (5093) -> Parakeet (5095) -> raw text
                     |
                     +-> DeepSeek v4.1 Flash on OpenCode Go -> cleaned text -> Goose
```

Goose's dictation setting is unchanged: provider `openai`, `OPENAI_HOST: http://127.0.0.1:5093`.
The layer took over port 5093 and Parakeet moved to 5095.

## Using it

- **Clean up (default):** just dictate. Filler words, false starts and repeats are removed,
  speech-to-text mistakes are fixed, and the meaning stays the same.
- **Translate:** start with "translate to Spanish" (or "translate this into French", any common
  language). The rest of the dictation comes out in that language, until you stop talking for
  about 10 seconds (`same_dictation_pause_seconds`).
- **Always one language:** set `"default_language": "English"` in `config.json` to get English
  even when you speak another language.
- **Long dictations:** Goose sends a new piece every time you pause. Each piece is cleaned with
  what you said just before it, so fragments keep their meaning. Pieces that are only filler
  ("Um", "Like") are dropped, and an um/uh at the start or end of a piece is removed before the
  LLM sees it. An um/uh in the middle is left to the LLM, since "I say um a lot" means it.
- Fewer than 3 words (like "yes" or "continue") skip the LLM.

If DeepSeek fails, takes longer than 6 seconds, or returns something suspicious (empty, or much
longer than what you said), you get Parakeet's raw text instead. Dictation never breaks because
of this layer.

## Prompt Stager (`/stage`)

A second pass over the whole message, with a chance to edit it before it goes anywhere.

1. Start a new Goose chat and type `/stage`. A panel opens in that chat and capture turns on.
2. Dictate as usual. While capture is on, the cleaned words go into the panel's text box
   instead of a chat box (from any Goose window).
3. **Rewrite** has DeepSeek turn the whole draft into one clear prompt in plain paragraphs.
   Edit by hand or keep talking at any time. Words said during a rewrite are added after it.
4. **Copy** puts the text on the clipboard and pauses capture. Paste it with Ctrl+V into any
   chat, including Claude Code and Codex sessions.

**Undo** takes back the last Rewrite or New prompt. **New prompt** empties the box and turns
capture back on. **Pause capture** sends dictation back to the chat box.

- Capture only counts while the panel is open. It checks in every second, and when it stops
  (chat closed, Goose quit) dictation goes back to the chat box within 20 seconds. After
  10 minutes with no dictation or edits, capture pauses by itself.
- The draft lives in the layer (`stage.json`), so it survives restarts. Two open panels show
  the same draft.
- The stager chat is a plain Goose chat on DeepSeek, because MCP App panels don't show in
  Claude or Codex ACP sessions. The chat does nothing with your draft.
- Rewrite rules are in `rewrite.md`, read on every rewrite. A rewrite that fails or hangs is
  tried once more (30 s, then 60 s). If that fails too, the draft stays as it was and the panel
  says so in red.
- After any failed DeepSeek request the layer starts a new OpenCode session. On 2026-12-16 the
  layer's one long-lived session got stuck and every rewrite on it hung.
- Settings in `config.json`: `stage_heartbeat_seconds`, `stage_idle_minutes`,
  `rewrite_first_try_seconds`, `rewrite_timeout_seconds`, `rewrite_max_tokens`.

## Files

| File | What it is |
|---|---|
| `config.json` | Settings, read on every dictation (no restart needed). `"enabled": false` turns cleanup off (an open stager still collects the raw words). |
| `prompt.md` | Instructions for DeepSeek. Edit freely, takes effect on the next dictation. |
| `rewrite.md` | Instructions for the stager's Rewrite button. Takes effect on the next rewrite. |
| `glossary.txt` | Names and terms to spell correctly, one per line. |
| `log.jsonl` | Every dictation and rewrite: raw text, output, mode, timings, and why raw text was used if it was. |
| `speech_layer.py` | The server. `python3 speech_layer.py --text "..."` tries the cleanup on any text. |
| `stage.py`, `stage.json` | The stager's draft (capture, edits, rewrite, undo) and where it is saved. |
| `stager/` | The `/stage` recipe (`stage.yaml`), its MCP extension (`server.py`) and the panel (`panel.html`). |
| Tests | `python3 -m unittest test_stage test_speech_layer`, `cd stager && python3 -m unittest test_server`, and `node stager/e2e/harness.js` (the panel against the real layer code with a fake Parakeet, DeepSeek and clipboard, on ports 5196 to 5198). No network. |
| `ensure.sh` | Starts Parakeet and the layer if they're down. Called from `/etc/rc.local` on boot. |
| `run-parakeet.sh`, `run-speech-layer.sh` | What the runit services run. |
| `install-parakeet.sh` | Downloads Parakeet (server v0.12.0, ONNX Runtime 1.25.1, int8 models) into the folder above. |

## Services

- `goose-parakeet`: `/etc/sv/goose-parakeet`, Parakeet from `/root/.local/share/goose/parakeet-server`,
  log in `server-5095.log` there. That folder survives container restarts. `/tmp` does not:
  the first install lived in `/tmp/audio-bench` and was wiped by a restart on 2026-12-16. If
  Goose ever says "Parakeet is not running", run `install-parakeet.sh` (it fetches only what is
  missing, about 1.4 GB in all), then `sv restart /etc/service/goose-parakeet`.
- `goose-speech-layer`: `/etc/sv/goose-speech-layer`, errors in `server.log` here.

Both are linked into `/etc/service` and started by `ensure.sh`, the same way as
`goose-thinking-proxy`. To restart one: `sv restart /etc/service/goose-speech-layer`.

## Undo

Stop the layer and move Parakeet back to 5093: change `-port 5095` to `-port 5093` in
`run-parakeet.sh`, then run `sv down /etc/service/goose-speech-layer` and
`sv restart /etc/service/goose-parakeet`. Remove the speech-layer line from `/etc/rc.local`.

To remove only `/stage`, delete its two lines under `slash_commands` in
`~/.config/goose/config.yaml` (the copy from before it was added is
`config.yaml.bak-stage-20261216-1252`).
