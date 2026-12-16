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
  language). The rest of the dictation comes out in that language. A long dictation arrives in
  pieces, and the pieces keep translating until you pause for a few seconds.
- **Always one language:** set `"default_language": "English"` in `config.json` to get English
  even when you speak another language.
- Fewer than 3 words (like "yes" or "continue") are passed through untouched.

If DeepSeek fails, takes longer than 6 seconds, or returns something suspicious (empty, or much
longer than what you said), you get Parakeet's raw text instead. Dictation never breaks because
of this layer.

## Files

| File | What it is |
|---|---|
| `config.json` | Settings, read on every dictation (no restart needed). `"enabled": false` turns cleanup off. |
| `prompt.md` | Instructions for DeepSeek. Edit freely, takes effect on the next dictation. |
| `glossary.txt` | Names and terms to spell correctly, one per line. |
| `log.jsonl` | Every dictation: raw text, output, mode, timings, and why raw text was used if it was. |
| `speech_layer.py` | The server. `python3 speech_layer.py --text "..."` tries the cleanup on any text. |
| `test_speech_layer.py` | `python3 -m unittest test_speech_layer` (no network). |
| `ensure.sh` | Starts Parakeet and the layer if they're down. Called from `/etc/rc.local` on boot. |
| `run-parakeet.sh`, `run-speech-layer.sh` | What the runit services run. |

## Services

- `goose-parakeet`: `/etc/sv/goose-parakeet`, Parakeet from `/tmp/audio-bench/parakeet-server`,
  log in `server-5095.log` there.
- `goose-speech-layer`: `/etc/sv/goose-speech-layer`, errors in `server.log` here.

Both are linked into `/etc/service` and started by `ensure.sh`, the same way as
`goose-thinking-proxy`. To restart one: `sv restart /etc/service/goose-speech-layer`.

## Undo

Stop the layer and move Parakeet back to 5093: change `-port 5095` to `-port 5093` in
`run-parakeet.sh`, then run `sv down /etc/service/goose-speech-layer` and
`sv restart /etc/service/goose-parakeet`. Remove the speech-layer line from `/etc/rc.local`.
