# Thinking / reasoning support by model

Goose desktop, verified 2026-12-12.

Two layers matter:

1. **Goose's own mapping.** The UI has five levels, but goose collapses them before
   sending: `off → low`, `max → high`. So by itself it never sends `none` or `max`.
2. **The local proxy** (`127.0.0.1:8890`). It reads the raw level from the session,
   ignores goose's collapsed value, and writes the real one. This is what the
   `opencode_go_cfg` provider and `custom_commandcode` use.

Legend: ✅ works — the setting reaches the model and changes behaviour.
⚠️ accepted but silently becomes another level. ❌ does nothing.

## Codex — gpt-6.3-astra (codex-acp)

| off | low | medium | high | xhigh | max |
|---|---|---|---|---|---|
| ⚠️ → medium | ✅ | ✅ | ✅ | ✅ | ✅ |

Codex's own logs confirm `max` and `low` land. Astra has no `off` level, so it falls
back to medium. This path does not use the proxy.

## Claude — claude-acp (default)

| off | low | medium | high | max |
|---|---|---|---|---|
| ❌ | ❌ | ❌ | ❌ | ❌ |

The adapter exposes no reasoning setting. Nothing to send.

## Commandcode — deepseek-v4.1-flash (`custom_commandcode`, via proxy)

| off | low | medium | high | xhigh | max |
|---|---|---|---|---|---|
| ✅ | ✅ | ✅ | ✅ | ✅ → max | ✅ |

Full range, because the proxy writes the value directly. The only provider with a
working `off`. Exception: `deepseek-v4.1-flash-fast` promotes `off` to `low`.

## OpenCode Go — built-in provider `opencode_go` (no proxy)

| model | off | low | medium | high | max |
|---|---|---|---|---|---|
| deepseek-v4.1-flash | ⚠️ → low | ✅ | ✅ | ✅ | ⚠️ → high |
| muse-ember-1.1-free | ⚠️ → low | ✅ | ✅ | ✅ | ⚠️ → high |
| hy4-flash | ❌ | ❌ | ❌ | ✅ | ⚠️ → high |

Verified: deepseek low = 0 thinking chars, high = 200–2,800. hy4 keeps thinking on
every level below high, because goose sends `low`/`medium` and hy4 only knows
`none`/`high`.

## OpenCode Go — provider `opencode_go_cfg` (via proxy)

Use this one when you need the ends of the range. Same models, real values on the wire.

| model | off | low | medium | high | max |
|---|---|---|---|---|---|
| muse-ember-1.1-free | ✅ → minimal | ✅ | ✅ | ✅ | ✅ |
| deepseek-v4.1-flash | ✅ → none | ✅ | ✅ | ✅ | ✅ |
| hy4-flash | ✅ → none | ✅ → none | ⚠️ → high | ✅ | ✅ → high |

Measured with the same prompt, same session settings:

| run | what the proxy sent | result |
|---|---|---|
| ember, low | `low` | 3.7s to first token, 987 output tokens |
| ember, max | `max` | 7.3s to first token, 1,395 output tokens |
| hy4, off | `none` | 0 thinking chars |
| hy4, high | `high` | 1,345 thinking chars |
| deepseek, max | `max` | 253 thinking chars |
| deepseek, off | `none` | 0–49 thinking chars |

Notes:

- **ember has no `none`** — the API rejects it, so `off` maps to `minimal`, its floor.
- **hy4 has no `medium`** — `medium` maps to `high`.
- The effort dropdown only appears after the desktop app is restarted, and the
  provider must be registered in `config.yaml`.
- The provider's `reasoning_options` may only list goose's own vocabulary:
  `low`, `medium`, `high`, `max`. Anything else (`minimal`, `xhigh`, a `none` type)
  makes goose drop the whole reasoning config, and no dropdown appears.

## Summary

- **Codex** — real values up to `max`; no `off`. No proxy involved.
- **Commandcode** — every level including `off`, through the proxy.
- **OpenCode built-in** — squeezed into `low` / `medium` / `high`; `max` collapses to
  high, `off` collapses to low, hy4 cannot be turned off.
- **OpenCode `opencode_go_cfg`** — full range through the proxy, including ember
  `max`, deepseek `none` and hy4 `off`.
- **Claude ACP** — no dial at all.
