# jarvis-core

The JARVIS core process: assistant state machine, dialogue/audio pipeline, pluggable engines
(LLM / STT / TTS / audio I/O) and the WebSocket server the UI connects to
(`ws://127.0.0.1:8765`, protocol in [`../protocol/`](../protocol/README.md)).
Design: [`../docs/architecture.md`](../docs/architecture.md).

## Setup (Windows, PowerShell)

Uses its own venv in `core/.venv` (git-ignored). Never installs into the global Python.

```powershell
cd core
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Runtime dependencies are only `websockets` and `httpx` (no torch — see ADR-0003). The optional
`voice` extra adds sherpa-onnx, numpy and sounddevice for the real speech engines.

## Run the demo server (no models, no microphone)

```powershell
.\.venv\Scripts\jarvis-core.exe --demo
# or: .\.venv\Scripts\python.exe -m jarvis_core --demo
```

Every engine is mocked: typing text gives *thinking → streamed reply → speaking* with a synthetic
voice signal driving `audio.level` at ~30 Hz; push-to-talk "hears" *"What's the weather like
today?"* (change with `--stt-mock-script`). Mock commands for UI work: send `/error` to exercise the
error state, `/long` for a long spoken reply.

Drive it from a second terminal without the UI:

```powershell
.\.venv\Scripts\jarvis-client.exe "Hello JARVIS"        # one text turn, prints every event
.\.venv\Scripts\jarvis-client.exe --ptt 2.5 --levels    # hold push-to-talk for 2.5 s
.\.venv\Scripts\jarvis-client.exe                       # interactive: text, /ptt 2, cancel, quit
```

> Git Bash rewrites arguments that start with `/` into paths (`/error` → `C:/Program Files/Git/error`).
> Use PowerShell, or prefix with `MSYS_NO_PATHCONV=1`.

## Run with a real LLM (llama-server)

```powershell
# terminal 1 — llama.cpp server (downloaded by scripts\setup.ps1; run from the repo root)
data\bin\llama-b13171-cpu\llama-server.exe -m data\models\llm\Qwen3.5-0.8B-Q4_K_M.gguf `
    -c 2048 -t 4 --host 127.0.0.1 --port 8080 --jinja
# terminal 2 — core (STT/TTS/audio still mocked in Phase 0)
.\.venv\Scripts\jarvis-core.exe --llm openai --llm-url http://127.0.0.1:8080/v1
```

If the server is not running the core still starts, logs a warning, and each turn reports
`error {code: "llm_unavailable"}` → state `error` → `idle` (on Windows the refused connection takes
~2 s to surface).

## Configuration

Settings live in [`../config/jarvis.toml`](../config/jarvis.toml) (shared with the launcher; every
key is commented there). Optional `config/jarvis.local.toml` overrides it per key and is git-ignored.
Precedence: built-in defaults < TOML < `JARVIS_*` env vars < command-line flags. Unknown keys and
wrong types are reported as errors at startup. `--no-config` ignores the files.

| Section | What it controls |
|---|---|
| `[core]` | WebSocket bind address/port (`127.0.0.1:8765`), extra allowed browser origins. |
| `[assistant]` | Name, how to address the user, local-time injection, system-prompt override. |
| `[llm]` | Backend (`openai` / `mock`), server URL, sampling, `reasoning = "off"`, history token budget. |
| `[llama_server]` | Launcher only: `cpu`/`vulkan` build, model path, ctx, threads, `-np`, `--cache-ram`. |
| `[stt]` | `mock` or `parakeet` (sherpa-onnx), model dir, Silero VAD model, threads. |
| `[tts]` | `mock`, `kokoro` (sherpa-onnx) or `none`; model dir, voice (`bm_george`, `af_heart`, ...), speed, threads. |
| `[audio]` | `input`: `mock`, `default`, `device:<name|index>`, `wav:<file>`; `output`: `mock`, `default`, `device:<...>`. |
| `[ui]`, `[launcher]` | Launcher only: UI mode (`exe`/`vite`/`none`), log directory. |

Common flags: `--config`, `--demo`, `--port`, `--llm`, `--llm-url`, `--max-tokens`,
`--temperature`, `--reasoning`, `--stt`, `--tts`, `--tts-voice`, `--audio-in`, `--audio-out`,
`--mock-speed`, `--allow-origin`, `-v` (`jarvis-core --help` for all). Env vars: `JARVIS_CONFIG`,
`JARVIS_HOST`, `JARVIS_PORT`, `JARVIS_LLM`, `JARVIS_LLM_URL`, `JARVIS_LLM_MODEL`,
`JARVIS_LLM_API_KEY`, `JARVIS_LLM_REASONING`, `JARVIS_STT`, `JARVIS_TTS`, `JARVIS_AUDIO_IN`,
`JARVIS_AUDIO_OUT`.

### Real voice (Phase 2 engines)

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[voice]"   # sherpa-onnx 2.0.4, numpy, sounddevice
```

* **TTS**: `[tts] engine = "kokoro"` + `[audio] output = "default"`. Each sentence is synthesised
  as soon as the LLM finishes it and played through the default output device. `audio.level` is
  computed from the samples actually played.
* **STT**: `[stt] engine = "parakeet"` + `[audio] input = "default"`. While push-to-talk is held,
  partial transcripts are re-decoded about once a second, and the final transcript comes on
  release. A Silero VAD gate returns `""` for silence or noise instead of a hallucinated sentence.
  With no microphone connected, a PTT turn reports `error {code: "audio_error"}`.
* **Voice-in without a microphone**: `[audio] input = "wav:C:/path/to/16k-or-any.wav"`. The file
  plays as if spoken into the mic (real-time), and capture ends at end of file. Press PTT once.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Covers the state machine, protocol validation (runtime validator vs. the JSON Schema and every
example in `protocol/examples/`), the sentence chunker, full text/voice/cancel/pre-emption/error
flows with time-compressed mocks, the OpenAI SSE client (including a real closed port), the
WebSocket server end to end (handshake, broadcast, bad input, version mismatch, Origin checks), and
that no heavyweight ML framework is imported. ~10 s.

## Footprint

```powershell
.\.venv\Scripts\python.exe scripts\measure_footprint.py --idle 60 --turns 3 -- --demo
```

Measured 2026-12-12 (Windows 11, Python 3.12.10; venv launcher + interpreter summed):

| Mode | Ready | Working set | Private | CPU idle | CPU during demo turns |
|---|---|---|---|---|---|
| `--demo` | 0.8 s | 32 MB | 19.5 MB | 0.0 % (< 1 tick in 60 s) | 1.0 % of one core |
| `--llm openai` | 1.1 s | 39 MB | 25 MB | 0.0 % | – |

## Adding an engine

1. Implement the interface from `jarvis_core/interfaces.py` in `jarvis_core/backends/<name>.py`.
   Raise `EngineError` subclasses (`STTError`, `TTSError`, …) on failure; run blocking inference in
   `asyncio.to_thread`; make cancellation stop promptly.
2. Add a branch in `backends/__init__.py::build_engines`, importing heavy libraries *inside* the
   branch, and a CLI choice in `cli.py`.
3. Add a test next to `tests/test_assistant.py` using the engine (or a fake of it).
