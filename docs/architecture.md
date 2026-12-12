# JARVIS — Architecture

Status: **Phase 1 done (text MVP), Phase 2 in progress (voice)**. Last updated 2026-12-12.

JARVIS is a local-first, JARVIS-style desktop assistant: text and voice chat, streamed spoken
replies, an animated holographic orb UI, and later conversation memory and computer automation.
It is a learning/experimentation project: open-source components only, no mandatory paid APIs, and
every major component swappable.

Decisions are recorded as ADRs in [`docs/adr/`](adr/README.md). The UI ⇄ core wire protocol is
specified in [`protocol/`](../protocol/README.md).

---

## 1. Constraints that shape everything

| Constraint | Consequence |
|---|---|
| **Existing hardware only** ([ADR-0005](adr/0005-existing-hardware-only.md)): Ryzen 5 5600GT (Zen 3, 6C/12T), Radeon Vega 7 iGPU (Vulkan 1.3, no ROCm, no NPU), 16 GB DDR4-2667 **single channel**, Windows 11. | No CUDA/ROCm. GPU offload only via llama.cpp's Vulkan backend, and the iGPU shares the same memory bus. |
| Single-channel DDR4-2667 ≈ **21 GB/s theoretical** (~15–17 GB/s practical). | LLM token generation is memory-bandwidth-bound: tokens/s ≈ bandwidth ÷ bytes read per token ≈ bandwidth ÷ model size. Small (≤2 B params, 4-bit) models are the sweet spot. |
| Typically **only ~3 GB RAM free** (the user's browsers stay open; we never close user processes). Measured today: 2.8–3.2 GB free of 15.4 GB. | Total assistant footprint must target **≤ ~2.5 GB**. Load lazily, prefer int8/Q4 weights, keep the core tiny. |
| No working microphone right now. | Voice path is developed against mock audio and WAV files; push-to-talk first ([ADR-0004](adr/0004-push-to-talk-first.md)). |
| Slower responses are acceptable. | Optimise for *perceived* latency (streaming everywhere, speak the first sentence early), measure honestly, prefer a smaller model over declaring the hardware insufficient. |
| Prefer ONNX Runtime / llama.cpp / sherpa-onnx over PyTorch ([ADR-0003](adr/0003-onnx-first-no-torch.md)). | `torch` costs ~1 GB RAM; the runtime path never imports it. |

---

## 2. Components and process boundaries

```
┌─────────────────────────────┐   ws://127.0.0.1:8765    ┌─────────────────────────────────────────┐
│ jarvis-ui  (Tauri 2)        │  JSON events, protocol   │ jarvis-core  (Python 3.12, asyncio)     │
│  WebView2 + WebGL shader orb│◄────────────────────────►│                                         │
│  chat transcript, PTT key   │       v1.0 (protocol/)   │  WebSocket server ── EventHub           │
└─────────────────────────────┘                          │        │                                │
                                                         │  Assistant (dialogue manager)           │
                                                         │   ├─ StateMachine idle/listening/…      │
                                                         │   ├─ AudioInput ─► STTEngine            │
                                                         │   ├─ LLMBackend ─► SentenceChunker      │
                                                         │   └─ TTSEngine ─► AudioOutput (+levels) │
                                                         │  (Phase 4) Memory   (Phase 5) MCP router│
                                                         └──────────────┬──────────────────────────┘
                                                                        │ HTTP, OpenAI-compatible
                                                                        │ /v1/chat/completions (SSE)
                                                         ┌──────────────▼──────────────────────────┐
                                                         │ llama-server (llama.cpp, CPU or Vulkan) │
                                                         │  GGUF Q4 model, prefix (KV) cache       │
                                                         └─────────────────────────────────────────┘
```

| Process | Language / runtime | Owns | Talks to |
|---|---|---|---|
| **jarvis-ui** | Tauri 2 (Rust shell) + WebView2 (TS/WebGL) | Rendering, input (text box, PTT key), orb animation. No business logic. | core via WebSocket |
| **jarvis-core** | Python 3.12, asyncio | State machine, audio I/O, STT, TTS, dialogue/history, (later) memory and tool routing. | UI (WS server), LLM (HTTP client) |
| **llama-server** | llama.cpp (C++), separate binary | LLM weights, KV cache, sampling. | core via OpenAI-compatible HTTP |

Why these boundaries:

* **UI is a thin client** ([ADR-0001](adr/0001-python-core-tauri-ui.md)). The core runs headless and can
  be driven by any WebSocket client (`jarvis-client`, tests, a future phone UI). A UI crash never
  kills a conversation.
* **The LLM is out of process** ([ADR-0002](adr/0002-llama-server-openai-api.md)). It is by far the
  largest component; it can be restarted, swapped (CPU ⇄ Vulkan build, different model, LM Studio,
  Ollama, a cloud endpoint) or moved to another machine without touching the core.
* **STT and TTS run in-process** in the core (sherpa-onnx / ONNX Runtime Python bindings, from
  Phase 2). They are small, latency-sensitive and exchange audio buffers at high rate; an extra
  process would add IPC and another runtime copy. The engine interfaces are async and
  self-contained, so either can be moved behind a process boundary later if isolation is needed.
* Inside the core, every turn is **one asyncio task**; new input pre-empts (cancels) the running
  turn, so turns never interleave. Blocking engine work (ONNX inference) must run in a worker thread
  (`asyncio.to_thread`) so the event loop keeps streaming `audio.level` at 30 Hz.

### Core package layout (`core/src/jarvis_core/`)

| Module | Role |
|---|---|
| `state.py` | Pure state machine: transition table, listeners. No I/O. |
| `protocol.py` | Envelope building/validation mirroring the JSON Schema (no runtime `jsonschema` dependency). |
| `interfaces.py` | `LLMBackend`, `STTEngine`/`STTStream`, `TTSEngine`, `AudioInput`, `AudioOutput`, error types. |
| `backends/` | `mock.py` (all mocks + WAV input), `openai_compat.py` (llama-server), factory in `__init__.py`. |
| `assistant.py` | Dialogue manager: turns, pre-emption, LLM→chunker→TTS→playback pipeline, events. |
| `chunker.py` | Splits streamed text into speakable sentences. |
| `server.py` | WebSocket server: Origin check, hello/version, per-client queues, broadcast. |
| `cli.py`, `client.py` | `jarvis-core` server entry point; `jarvis-client` terminal client. |

---

## 3. Data flow of a voice turn

```
 UI                    core: Assistant                                     llama-server
 │ ptt.start ─────────►│ state→listening (turn t-7)                           │
 │                     │ AudioInput.capture ──► STTStream.accept (streaming)  │
 │◄── audio.level mic ─│  ~30 Hz                                              │
 │◄── transcript.partial                                                      │
 │ ptt.stop ──────────►│ state→thinking  (immediate feedback)                 │
 │                     │ STTStream.finalize                                   │
 │◄── transcript.final │                                                      │
 │                     │ POST /v1/chat/completions stream=true ──────────────►│ prompt eval (prefix-cached)
 │◄── assistant.delta ─│◄──────────────────────────────── SSE deltas ─────────│ token generation
 │                     │ SentenceChunker: first complete sentence ─► TTS      │
 │◄── state→speaking ──│ first audio chunk plays                              │
 │◄── audio.level tts ─│ AudioOutput.play (+ levels) while LLM keeps streaming│
 │◄── assistant.done ──│ (text complete; audio may still be playing)          │
 │◄── state→idle ──────│ last sentence played                                 │
```

Key properties:

1. **Streaming everywhere.** STT partials while the button is held; LLM deltas as they are
   generated; TTS starts on the first complete sentence (`SentenceChunker`), not the full reply.
2. **Pre-emption.** `ptt.start`/`user.text` during `thinking`/`speaking` cancels the turn
   (HTTP stream closed, TTS and playback stopped, `assistant.done{finish_reason:"cancelled"}`).
   This is button-driven barge-in; VAD-driven barge-in comes in Phase 3.
3. **Failures are turn-scoped.** An engine error emits `error{code}` → state `error` → `idle` after
   1.5 s. The core never exits because a backend is down; the next turn simply retries.
4. **Short-term history** (last 8 user/assistant pairs) is sent with each request; llama-server's
   prefix cache means only the new tokens are evaluated (measured: 6–45 new tokens per turn).

Text turns are the same minus the capture/STT stage.

---

## 4. Memory budget (16 GB machine, ~3 GB actually free)

Target: whole assistant **≤ 2.5 GB resident**, leaving headroom for the user's browsers.

| Component | Budget | Basis |
|---|---|---|
| jarvis-core (Python, no engines) | **≤ 60 MB** | **Measured** 32 MB working set / 20 MB private (demo), 39 / 25 MB with the HTTP LLM client (see §9). |
| + sherpa-onnx runtime + Silero VAD | ~40 MB | Measured as part of the engine numbers below. |
| STT: Parakeet-TDT-0.6B v2 int8 | **+683 MB** | **Measured** (RSS delta at load). Loaded **lazily**: skipped while no input device exists, loaded on the first push-to-talk. |
| TTS: Kokoro-82M multi-lang v1.0 **fp32** | **+465–485 MB** | **Measured**. The int8 export is smaller (+290 MB) but *slower than real time* on this CPU (RTF ~1.5 vs 0.66), so fp32 is the default. |
| llama-server + Qwen3.5-2B Q4_K_M (Vulkan, -ngl 99, ctx 4096, -np 1) | **~2.1–2.3 GB** | **Measured**: 2.05 GB working set / 2.3 GB private (benchmark peak RSS 2.2 GB). |
| jarvis-ui (Tauri/WebView2) | ~180–200 MB | **Measured** private bytes (see `ui/README.md`). |
| **Total (measured, private bytes, final run)** | **~3.6 GB** default / **~2.4 GB** with `-Backend cpu` | llama-server 2.24 GB (Vulkan) or 1.01 GB (CPU build) + core 1.17 GB (Kokoro fp32 loaded, STT not loaded: no mic) + UI 0.20 GB. With a mic, Parakeet adds ~0.6 GB. Free RAM during the final run: ~2.1 GB. |

Rules that keep us inside the budget:

* **4B-class models are out of budget** (~2.5 GB weights alone) unless the user closes other apps.
* llama.cpp **mmaps** weights: Windows can trim them under pressure, but they are then re-read from
  disk → multi-second stalls. Do not use `--mlock` (it would push the user's apps into swap).
  Keep ctx at 2048–4096; KV cache grows linearly with it.
* Load STT/TTS lazily on first use and allow unloading after an idle timeout (Phase 3 polish).
* Vulkan offload on the Vega 7 uses **shared system RAM** (UMA). It does not create memory; it moves
  weights into the iGPU's carve-out/shared pool. Measure before adopting it.
* No `torch`, no `transformers` in the runtime path ([ADR-0003](adr/0003-onnx-first-no-torch.md)).

---

## 5. Latency budget

Bandwidth math for token generation (upper bound, ~16 GB/s practical):
0.8B Q4 (0.5 GB) ≈ 30 tok/s · 1.2B Q4 (0.7 GB) ≈ 22 tok/s · 2B Q4 (1.2 GB) ≈ 13 tok/s ·
4B Q4 (2.5 GB) ≈ 6 tok/s. **Measured** with Qwen3.5-0.8B Q4_K_M on the CPU build (4 threads):
**20–23 tok/s generation, 115–123 tok/s prompt processing**.

Voice turn, from releasing push-to-talk to hearing the first word:

| Stage | Target | Notes |
|---|---|---|
| PTT release → `transcript.final` | ≤ 0.6 s | Streaming STT does most work while the button is held. |
| transcript → first LLM token | ≤ 0.5 s | **Measured 0.13–0.40 s** (0.8B, CPU, warm prefix cache, short history). |
| first token → first sentence complete | 0.5–1.5 s | ~12–20 tokens; ~0.7 s at 22 tok/s, ~1.5 s at 13 tok/s (2B). |
| sentence → first audio sample | ≤ 0.8 s | Kokoro on 2 CPU threads (estimate; benchmark). Must share CPU with ongoing LLM generation. |
| **Time to first audio** | **≤ 2.5 s typical, ≤ 4 s acceptable** | Measured with mock STT/TTS: `speaking` at 1.2–1.4 s after the text arrived. |
| Text mode: time to first token | ≤ 0.5 s | Measured 0.13–0.40 s. |
| UI: `audio.level` rate / state render | 30 Hz / < 50 ms | |

CPU contention plan: LLM generation is bandwidth-bound, so llama-server gets 4 threads (more do not
help); TTS gets 2 ONNX intra-op threads while the LLM streams; STT runs when the LLM is idle and
may use 4–6. Both compete for the same memory bus, so TTS-while-generating will slow both a bit —
to be measured in Phase 2.

Known slow paths: a refused TCP connect to `127.0.0.1` takes **~2 s on Windows** (SYN retries), so
an `llm_unavailable` error surfaces ~2 s after the user's input. Acceptable; the startup health
probe runs in the background so it does not delay the UI connecting.

---

## 6. Extension points (how to swap things)

| To swap… | Do this | Nothing else changes because… |
|---|---|---|
| **LLM model / runtime** | Point `--llm-url` at any OpenAI-compatible server (llama-server CPU or Vulkan build, LM Studio, Ollama `/v1`, vLLM, a cloud API with `JARVIS_LLM_API_KEY`). For a non-HTTP backend, implement `LLMBackend.stream_chat`. | The core only speaks `/v1/chat/completions` with `stream:true`. |
| **STT engine** | Implement `STTEngine.create_stream()` → `STTStream.accept/finalize` in `backends/`, add a `--stt` choice. | The assistant only sees partial/final strings. |
| **TTS engine** | Implement `TTSEngine.synthesize(text) → AsyncIterator[AudioChunk]`, add a `--tts` choice. | Playback, levels and chunking are engine-agnostic. |
| **Microphone / speaker** | Implement `AudioInput.capture` / `AudioOutput.play` (e.g. `sounddevice`). `--audio-in wav:<file>` already replaces the mic. | Audio is plain mono int16 `AudioChunk`s. |
| **UI** | Any WebSocket client implementing [protocol v1](../protocol/README.md). | The core has no UI-specific logic; capabilities are advertised in `hello`. |
| **Language** | STT/TTS model choice + system prompt. | Nothing in the pipeline assumes English except the mock script and the sentence splitter's abbreviation list. |
| **Protocol** | Add optional payload fields/types → bump MINOR; breaking change → bump MAJOR. | Receivers ignore unknown fields; MAJOR mismatch is rejected at `hello`. |

Engine rule: heavy imports (`sherpa_onnx`, `onnxruntime`) happen lazily inside the factory branch
that needs them, so unused engines cost no RAM.

---

## 7. Essential vs optional features

| Essential (MVP) | Optional / later |
|---|---|
| Text chat with streamed replies | Wake word ("Jarvis") |
| Push-to-talk voice input | VAD-driven hands-free turn taking, barge-in while speaking |
| Spoken, streamed replies (first sentence early) | Voice cloning / multiple voices |
| Orb with idle/listening/thinking/speaking/error states driven by real audio levels | Fancy orb effects, themes, tray mode |
| Cancel at any time | Multi-language auto-detection |
| Short-term conversation history | Long-term memory (RAG over past conversations, user facts) |
| Graceful errors when a backend is down | Tool use / computer automation via MCP |
| Runs within ~2.5 GB on the existing PC | Vulkan iGPU offload (only if measured to help) |

---

## 8. Security and privacy

* Everything binds to **127.0.0.1**; nothing leaves the machine unless the user points `--llm-url` at
  a remote API.
* Browsers can open WebSockets to localhost from *any* web page, so the core **checks the `Origin`**
  header on the handshake and rejects foreign origins with HTTP 403 (allow-list: native clients
  without Origin, Tauri origins, localhost/127.0.0.1 dev servers). This matters before Phase 5 adds
  actions. A per-launch token (Tauri passes it to the core) is a candidate hardening step for Phase 5.
* Before tool execution exists (Phase 5), every tool needs an explicit allow-list and a confirmation
  step for anything destructive.
* Conversation memory (Phase 4) will be stored locally in the data directory, never in the repo.

---

## 9. Measured: core footprint (Phase 0)

Measured 2026-12-12 with `core/scripts/measure_footprint.py` (psutil; Windows 11; Python 3.12.10;
2.8 GB RAM free during the run). On Windows a venv's `python.exe` is a ~4 MB launcher that spawns
the real interpreter; numbers are the sum of both.

| Configuration | Ready (process start → port listening) | Working set | Private bytes | CPU idle, no client (60 s) | CPU idle, 1 client (30 s) | CPU during demo turns |
|---|---|---|---|---|---|---|
| `--demo` (all mocks) | 0.8 s | 32 MB | 19.5 MB | 0.0 % | 0.0 % | 1.0 % of one core (0.09 % of machine) |
| `--llm openai` (server down) | 1.1 s | 39 MB | 25 MB | 0.0 % | 0.0 % | – |

"0.0 %" means less than one Windows CPU-time tick (15.6 ms) in 60 s, i.e. < 0.03 %: the asyncio
proactor loop sleeps in the kernel with no timers armed; the only periodic work is a WebSocket ping
every 20 s per client. The core's own overhead is negligible next to the engines.

Live check (not a benchmark): core + llama.cpp b13171 CPU build + Qwen3.5-0.8B Q4_K_M, ctx 2048,
4 threads, mock TTS. First delta 0.13–0.40 s, `speaking` at 1.2–1.4 s, 20–23 tok/s. Qwen3.5 is a
reasoning model: with thinking enabled, a simple question spent all 512 tokens (28 s) on hidden
reasoning and produced no answer — hence `--reasoning off` is the default (sends
`chat_template_kwargs: {enable_thinking: false}`).

---

## 9b. Measured: integrated prototype (Phase 1–2)

Measured 2026-12-12 with `core/scripts/measure_turns.py` against the full stack started by
`scripts/run-jarvis.ps1` (llama.cpp b13171 Vulkan, Qwen3.5-2B Q4_K_M, `-t 6 -ngl 99 -c 4096 -np 1`).

| What | Result |
|---|---|
| Launcher: process start → everything ready | 22.3 s cold (Vulkan model load 20.4 s), 8.9 s warm (file cache) |
| Startup warm-up request (persona prompt, 283 tokens) | 1.8–2.0 s, in the background after the UI can connect |
| **Time to first token** (text turn, UI protocol path, 5-turn conversation) | **median 0.86 s** (0.69–1.19 s). Turn 1 is 0.75 s thanks to the warm-up; it would be ~6.4 s cold (benchmark). |
| Prompt tokens re-evaluated per turn (prefix cache) | 47–125 (the new message + the previous turn, whose time note changed) |
| Generation speed | 9–11 tok/s |
| Parakeet STT, 7.5 s LibriSpeech clip | exact transcript, 0.78 s (RTF 0.105, 4 threads) |
| Kokoro fp32, 2 threads (alone) | RTF 0.66 (0.50 at 4 threads); int8 export RTF ~1.5 |
| Time to speech, first version (whole first sentence, synthesis serialised with playback) | 5.3–9.0 s, too slow |
| **Time to speech** after the fixes (short first chunk + synthesis overlapped with playback), text turns, Kokoro fp32 on the real speaker | **median 3.4 s** (2.7–4.9 s) from sending the message |
| **Voice turn**: WAV "What is the capital of Japan?" → Parakeet → LLM → Kokoro → speaker | transcript **0.17–0.22 s** after end of speech, first token 0.70–0.84 s, **speech starts 3.0–3.8 s** after end of speech; transcript exact |
| Prompt tokens evaluated per turn | 28–111: llama-server reuses ~96% of the cached prompt (`f_keep` 0.965); what remains is the new message, its time note and template tokens. |
| RAM (private bytes), steady state after 5 turns | llama-server **2.2–2.4 GB**; core with Kokoro fp32 **0.95–1.19 GB**; core with Kokoro + Parakeet **1.75 GB**. ONNX Runtime pools make private bytes ~2× the load-time RSS delta. Free RAM fell to 1.4–1.9 GB during runs. |

Quality notes (Qwen3.5-2B, honest): answers are fluent and follow the persona, history and the
injected date work, but it occasionally confuses pronouns ("I asked you…" for "you asked me…")
and can state false facts confidently (it claimed the Moon has a subsurface ocean). The persona
prompt tells it to admit uncertainty; a small model will still slip.

### RAM trim (time-boxed), one change at a time

| Change | Private bytes | Latency effect | Kept? |
|---|---|---|---|
| llama-server `--load-mode none` (no mmap) | 2.24 → 2.23 GB | none | no (no gain) |
| llama-server **CPU build** instead of Vulkan (2B) | **2.24 → 1.01 GB** (WS 2.03 → 1.98 GB: weights stay file-backed and reclaimable) | gen 11.3 → 9.5 tok/s; time-to-speech median 3.4 → 4.2 s | as the `-Backend cpu` option and in `low-memory`; **not default** (> 0.5 s latency) |
| Kokoro: drop zh lexicon | −15 MB | none; English output identical, names unchanged | yes |
| ONNX Runtime arena / memory pattern | not configurable through sherpa-onnx 2.0.4's Python API | – | n/a |
| STT lazy loading (no mic → not loaded) | −0.6 GB today | none | yes |
| ctx 3072, KV q8_0, `--no-host` | not measured (time box) | – | – |

## 10. Roadmap

| Phase | Goal | Exit criteria |
|---|---|---|
| **0 — Spikes & skeleton** *(now)* | Architecture, protocol v1, core skeleton with mocks, UI skeleton, model benchmarks. | Demo mode drives the UI orb through every state; benchmarks pick default LLM/STT/TTS with measured RAM and speed. |
| **1 — Text MVP** | Type → streamed reply from llama-server in the UI, history, cancel, error states. | Daily-usable text chat; first token ≤ 0.5 s; llama-server lifecycle documented (or launched by the core). |
| **2 — Voice MVP** | Real TTS (Kokoro ONNX) + real STT (sherpa-onnx) behind push-to-talk; real speaker output with levels. | Time to first audio ≤ 2.5–4 s; total RAM ≤ 2.5 GB; works with WAV input until a mic is available. |
| **3 — Hands-free** | Silero VAD endpointing, wake word, barge-in (stop speaking when the user talks), echo handling. | Can hold a conversation without touching the keyboard; false wake rate acceptable. |
| **4 — Memory** | Persistent conversation log, summarisation, retrieval of relevant past facts (small ONNX embedding model, SQLite). | Recalls user facts across restarts within the RAM budget. |
| **5 — Actions / MCP** | Tool router as an MCP client: open apps, files, web search, timers, system info. Confirmation for risky actions. | Safe, allow-listed actions with visible confirmations. |
| **6 — Polish** | Tray/autostart, settings UI, model manager, idle unloading, installers, themes. | Starts with Windows, low idle footprint, easy model swaps. |

---

## 11. Open questions and risks

1. **Default models** — see `docs/benchmarks/`. Early data: 0.8B Q4 runs
   at 20–23 tok/s on CPU; quality of 0.8–2B models for an assistant persona is the open question.
2. **Vulkan iGPU** — may help prompt processing; unlikely to help generation (same memory bus);
   costs shared RAM. Needs measurement, not assumption.
3. **Who launches llama-server?** Phase 1 decision: user-run script vs. core-managed child process
   (start on demand, stop after idle to free ~1 GB). Leaning towards core-managed with an opt-out.
4. **TTS while generating** contends for CPU and bandwidth — measure in Phase 2; fall back to
   Piper or fewer threads if the LLM slows too much.
5. **Microphone** — currently none; the Bluetooth headset's HFP mic is 16 kHz narrowband, fine for
   STT, but switching it to HFP degrades playback quality. Revisit when hardware is connected.
6. **Audio playback device** — `sounddevice` (PortAudio) vs. WASAPI directly; decide in Phase 2.
