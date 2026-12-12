# JARVIS core ⇄ UI event protocol — v1.0

The UI (Tauri/WebView2) and `jarvis-core` (Python) talk over **one local WebSocket**:

```
ws://127.0.0.1:8765        (default; core binds to loopback only)
```

| File | Purpose |
|---|---|
| [`schema/jarvis-protocol.schema.json`](schema/jarvis-protocol.schema.json) | **Source of truth.** JSON Schema (draft 2020-12). `#/$defs/CoreToUi` and `#/$defs/UiToCore` validate each direction. |
| [`examples/core-to-ui/`](examples/core-to-ui), [`examples/ui-to-core/`](examples/ui-to-core) | One valid example per message type (good UI test fixtures). |
| [`examples/invalid/`](examples/invalid) | Messages that must be rejected. |
| [`typescript/jarvis-protocol.d.ts`](typescript/jarvis-protocol.d.ts) | Hand-written TS types mirroring the schema, for the UI. |

`core/tests/test_protocol.py` checks that every example validates against the schema, every
invalid example is rejected, and that the core's runtime validator agrees with the schema.

## 1. Framing and envelope

* Each WebSocket **text** frame contains exactly **one** JSON object (UTF-8). No binary frames in v1.
* Every message has exactly these four top-level keys:

```json
{ "type": "assistant.delta", "id": "c-42", "ts": 1765522801900, "payload": { "text": "It is " } }
```

| Key | Type | Meaning |
|---|---|---|
| `type` | string | Message type, dotted lowercase (`state.changed`). |
| `id` | string (1–128 chars) | Unique per sender per connection. Opaque. Used in logs and `error.payload.ref_id`. |
| `ts` | integer | Sender wall-clock time, **milliseconds since Unix epoch** (`Date.now()` / `time.time_ns()//1e6`). Informational only — ordering is the frame order. |
| `payload` | object | Type-specific. **Always present**; `{}` when the type has no fields. |

Extra top-level keys are invalid. Extra **payload** keys are allowed and must be ignored by
receivers (that is how minor versions add fields).

## 2. Messages

### core → ui

| `type` | `payload` | Notes |
|---|---|---|
| `hello` | `protocol_version: "1.0"`, `capabilities: string[]`, `server?: {name, version}`, `backends?: {llm, stt, tts, …: string}` | Sent immediately on connect, before anything else. |
| `state.changed` | `state: idle\|listening\|thinking\|speaking\|error`, `previous?: state`, `turn_id?` | Sent on every transition, and once right after `hello` as a **snapshot** (no `previous`). The UI orb should be driven only by this. |
| `audio.level` | `source: mic\|tts`, `rms: 0..1` | ~30 Hz while listening (`mic`) or speaking (`tts`). Linear RMS of the last ~33 ms frame, full scale = 1. A final `rms: 0` is sent when a source stops. Not sent while idle. |
| `transcript.partial` | `text`, `turn_id?` | Current STT hypothesis while listening. **Replaces** the previous partial. |
| `transcript.final` | `text`, `turn_id?` | Final user utterance after `ptt.stop`. May be `""` (nothing heard → turn ends, back to idle). |
| `assistant.delta` | `text` (non-empty), `turn_id?` | Streamed reply fragment — **append** to the current reply bubble. |
| `assistant.done` | `text`, `turn_id?`, `finish_reason?: stop\|length\|cancelled\|error` | End of the reply **text** stream; `text` is the authoritative full reply. Audio may still be playing (state stays `speaking` until playback ends). |
| `error` | `code`, `message`, `fatal?`, `turn_id?`, `ref_id?` | See §5. |

### ui → core

| `type` | `payload` | Notes |
|---|---|---|
| `hello` | `client: string`, `protocol_version: "1.0"` | Should be the first message the UI sends. |
| `user.text` | `text` (1–8000 chars, not all whitespace) | Typed input. Starts a turn (pre-empts any running turn). |
| `ptt.start` | `{}` | Push-to-talk pressed: start capturing (pre-empts any running turn, e.g. interrupts speech). |
| `ptt.stop` | `{}` | Push-to-talk released: finish capture, transcribe, reply. |
| `cancel` | `{}` | Abort whatever is happening (capture, generation, speech) → `idle`. |

`turn_id` (optional everywhere it appears) is assigned by the core per turn (`t-1`, `t-2`, …). A UI
that tracks it can ignore late events from a turn it has already seen cancelled. A UI that ignores
it still works because the core never interleaves two turns.

## 3. Handshake and versioning

```
UI connects ─────────────────────────────►
           ◄──── hello {protocol_version:"1.0", capabilities:[…]}
           ◄──── state.changed {state:"idle"}          (snapshot)
hello {client:"jarvis-ui/0.1", protocol_version:"1.0"} ──►
```

* `protocol_version` is `"MAJOR.MINOR"`. Same MAJOR = compatible; a MINOR bump only adds optional
  payload fields, message types or capability strings.
* If the client's MAJOR differs, the core sends `error {code:"unsupported_version", fatal:true}` and
  closes with WebSocket close code **4001**.
* Receivers ignore unknown payload fields and unknown capability strings. The core answers an
  unknown `type` with `error {code:"unknown_type"}`; the UI should silently ignore unknown types.
* The core accepts messages sent before the client `hello` (lenient), but clients should not rely on it.
* Multiple UI clients may connect at once; every core→ui event is broadcast to all of them.

## 4. State machine

```
             ptt.start                 ptt.stop
   ┌──────► listening ──────────────────────────┐
   │                                            ▼
 idle ─────────────── user.text ────────────► thinking ── first TTS audio ──► speaking
   ▲                                            │                              │
   │                          reply finished (no TTS / empty transcript)       │ playback finished
   └────────────────────────────────────────────┴──────────────────────────────┘
   any state ── cancel ──► idle          any non-idle ── failure ──► error ──(~1.5 s)──► idle
```

* **Pre-emption:** `user.text` or `ptt.start` while `listening|thinking|speaking|error` cancels the
  current turn (if a reply was in progress, `assistant.done {finish_reason:"cancelled"}` is emitted
  first) and starts the new one. This is push-to-talk "barge-in" without any VAD.
* `ptt.stop` when not `listening`, or `cancel` when `idle`, is silently ignored. (Capture can end on
  its own — max duration reached, or a WAV test input ran out — so a late `ptt.stop` is normal.)
* `error` state is entered only when a turn fails (LLM unreachable, TTS crash …). It returns to
  `idle` automatically after ~1.5 s, or immediately when the user sends new input.
* Protocol errors (bad JSON, unknown type) **never** change state.

### Typical text turn

```
ui  → user.text {text:"Hi"}
core→ state.changed {state:"thinking", previous:"idle", turn_id:"t-1"}
core→ assistant.delta {text:"Good "} … assistant.delta {text:"evening."}
core→ state.changed {state:"speaking", previous:"thinking", turn_id:"t-1"}   (first sentence synthesised)
core→ audio.level {source:"tts", rms:0.12} …  (~30 Hz)
core→ assistant.done {text:"Good evening. …", finish_reason:"stop", turn_id:"t-1"}
core→ audio.level {source:"tts", rms:0}
core→ state.changed {state:"idle", previous:"speaking", turn_id:"t-1"}
```

Note that `state → speaking` may arrive *before* `assistant.done` (speech starts after the first
sentence while the LLM is still generating). Deltas can keep arriving while speaking.

### Typical voice turn

```
ui  → ptt.start
core→ state.changed {state:"listening", turn_id:"t-2"}
core→ audio.level {source:"mic", …} … transcript.partial {text:"what's the"} …
ui  → ptt.stop
core→ state.changed {state:"thinking", previous:"listening", turn_id:"t-2"}   (immediately)
core→ audio.level {source:"mic", rms:0}
core→ transcript.final {text:"What's the time?", turn_id:"t-2"}
      … then exactly as a text turn …
```

## 5. Errors

| `code` | When | State change? |
|---|---|---|
| `invalid_message` | Not JSON / fails schema | no |
| `unknown_type` | Valid envelope, unknown `type` | no |
| `unsupported_version` | Client MAJOR ≠ core MAJOR (`fatal:true`, close 4001) | no |
| `invalid_state` | Reserved: a request that is impossible in the current state | no |
| `llm_unavailable` | Cannot connect to the LLM server | → `error` → `idle` |
| `llm_error` | LLM server returned an error / bad stream | → `error` → `idle` |
| `stt_error`, `tts_error`, `audio_error` | Engine or device failure | → `error` → `idle` |
| `internal` | Bug in the core | → `error` → `idle` |

`ref_id` points to the offending client message when there is one; `turn_id` to the failed turn.
UIs must handle unknown codes generically (show `message`).

## 6. Rates, sizes, security

* Max frame size 1 MiB (core enforces). `user.text` ≤ 8000 chars.
* `audio.level` ≤ ~30 Hz per source; the core drops level messages for a client that is falling
  behind rather than buffering them. Other messages are never dropped.
* The core only binds to `127.0.0.1` and **rejects browser handshakes whose `Origin` is not
  allow-listed** (HTTP 403). Default allow-list: no `Origin` header (native clients),
  `tauri://localhost`, `http(s)://tauri.localhost`, and `http(s)://localhost|127.0.0.1` on any port
  (Vite dev server). This stops arbitrary web pages in the user's browser from driving the assistant
  (cross-site WebSocket hijacking), which matters once tools/actions exist. Configure with
  `--allow-origin`.

## 7. Changelog

* **1.0** (Phase 0) — initial version, from the draft. Additions over the draft (all optional):
  `turn_id`, `state.changed.previous`, `assistant.done.finish_reason`, `error.fatal`, `error.ref_id`,
  `error.turn_id`, `hello.server`, `hello.backends`. `ts` fixed as epoch-milliseconds integer.
