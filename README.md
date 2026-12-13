# JARVIS

A local, private JARVIS-style voice assistant for Windows: type (or speak) to it, it streams a reply
from a language model running on your own PC, reads it aloud and animates a holographic orb. No
cloud account and no API keys.

![The orb in its five states: idle, listening, thinking, speaking, error](docs/images/orb-states.png)

> **Status: working prototype.** Text chat and spoken replies work. Voice input is implemented and
> tested with audio files, but not yet with a live microphone.

## Features

* Streaming chat with a local LLM (llama.cpp, Qwen3.5-2B), with short-term conversation history
* Spoken replies, sentence by sentence (Kokoro via sherpa-onnx)
* Push-to-talk speech recognition (Parakeet + Silero VAD via sherpa-onnx)
* Animated orb UI (idle / listening / thinking / speaking / error) as a browser page or a Tauri desktop app
* One command starts and stops everything; every engine is swappable and configurable

## Requirements

* **Windows 11** (Windows 10 should work but is untested)
* **RAM:** 16 GB recommended, with about 4 GB free while it runs. With less, use the low-memory profile.
* **CPU:** a recent 6-core desktop CPU or better. Tested on a Ryzen 5 5600GT (Vega 7 iGPU, 16 GB
  single-channel DDR4). A Vulkan-capable GPU or iGPU is optional; there is a CPU fallback.
* **Disk:** about 6 GB for models, llama.cpp and packages
* [Python 3.12](https://www.python.org/downloads/) (with the `py` launcher),
  [Node.js LTS](https://nodejs.org/), [Git](https://git-scm.com/)
* Optional, only for the desktop window: [Rust](https://rustup.rs/) (1.92+), Visual Studio C++ Build
  Tools, WebView2 (part of Windows 11)

## Setup

```powershell
git clone https://github.com/Harish-A1/JARVIS.git
cd JARVIS
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
```

This creates `core\.venv`, installs the UI packages and downloads llama.cpp and the models (about
2.5 GB) into `data\`. It is safe to run again; finished items are skipped. Add `-LowMemory` to also
download the small 0.8B model. To keep the data elsewhere, set the `JARVIS_DATA_DIR` environment
variable before running setup and JARVIS.

### Manual downloads

If you prefer to fetch files yourself, place them like this under `data\`:

| Folder | Download | Licence |
|---|---|---|
| `bin\llama-b13171-vulkan\`, `bin\llama-b13171-cpu\` (unzipped) | [llama.cpp b13171](https://github.com/ggml-org/llama.cpp/releases/tag/b13171), Windows x64 Vulkan and CPU zips | MIT |
| `models\llm\` | [Qwen3.5-2B-Q4_K_M.gguf](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF) (and optionally [0.8B](https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF)) | Apache-2.0 |
| `models\stt\silero_vad.onnx` and `models\stt\sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8\` | [sherpa-onnx ASR models](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models) | MIT / CC-BY-4.0 |
| `models\tts\kokoro-multi-lang-v1_0\` | [sherpa-onnx TTS models](https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models) | Apache-2.0 (espeak-ng data: GPL-3.0) |

Full list: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Launch and stop

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run-jarvis.ps1
```

The first start takes about 20-30 seconds. If the desktop app has been built, it opens; otherwise
the UI opens in your browser at `http://127.0.0.1:5173`. **Ctrl+C** in the terminal stops
everything (closing the desktop window also does). Closing only a browser tab does not stop JARVIS.
Logs are written to `data\logs\`.

To build the desktop app (optional, about 10 minutes the first time):

```powershell
cd ui
npm run tauri:build      # -> ui\src-tauri\target\release\jarvis-ui.exe
```

| Option | Effect |
|---|---|
| `-Ui vite` / `-Ui exe` / `-Ui none` | Browser UI, desktop app, or no UI |
| `-Backend cpu` | CPU build of llama.cpp: about 1.2 GB less RAM, speech starts about 0.8 s later |
| `-Profile low-memory` | Qwen3.5-0.8B on the CPU: about 1.7 GB less RAM, noticeably weaker answers |
| `-Model <file.gguf>` | Use another model |
| `-Demo` | Everything mocked: try the UI without any model |

## Use it from your phone (text chat)

Off by default. To allow a phone on the same home Wi-Fi for one run:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run-jarvis.ps1 -Lan
```

Open the printed `http://<pc-address>:8766/#pair=...` link on the phone (or scan the QR code) for text chat in the
browser, or use the **Android app** for voice too: see [docs/android-app.md](docs/android-app.md).
Windows Firewall must allow inbound TCP 8765 and 8766 from your local subnet; run this once in an
administrator PowerShell:

```powershell
New-NetFirewallRule -DisplayName "JARVIS phone access" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765-8766 -RemoteAddress LocalSubnet -Profile Private,Public
```

The rule only admits devices on your local subnet. If Windows Firewall has a *block* rule for
Python (from an earlier "Cancel" on its prompt), disable it, because block rules take priority. Phone turns are never
spoken on the PC: the browser is text only, and the app records and plays on the phone. The connection is not encrypted,
so use it only on a network you trust. `-NewToken` unpairs all phones. Set `lan = true` under
`[core]` in `config/jarvis.local.toml` to keep it on.

**Known issue:** voice in the Android app works but feels slow (late microphone start and late speech),
and in one test the spoken reply was not heard. Details: [docs/android-app.md](docs/android-app.md#known-issues).

## Use JARVIS away from home

Opt-in, through a free [Cloudflare quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/)
(no account, no router or firewall changes):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Tunnel        # once: downloads cloudflared
powershell -ExecutionPolicy Bypass -File .\scripts\run-jarvis.ps1 -Tunnel
```

It prints an `https://<random-words>.trycloudflare.com/#pair=<token>` link. Paste it into the app's pairing
screen, or open it in a phone browser (where push-to-talk also works, because the page is secure).

**Read before using it:**

* **Anyone who has the link can use JARVIS on your PC.** Do not share it. `-NewToken` revokes it.
* In this mode every client needs the code, including ones on the PC. The language model server is not exposed.
* Traffic passes through Cloudflare, which can see the conversation (encrypted to Cloudflare, not end to end).
* The PC must stay on. The address is different on every run, so you pair again each time.
* Quick tunnels have no uptime guarantee. A permanent address needs a Cloudflare account and a domain (not set up here).
* Stop JARVIS (Ctrl+C) to close the tunnel.

## Configuration

All settings are in [`config/jarvis.toml`](config/jarvis.toml) (model, threads, context size, voice,
audio devices, ports, persona). Put your own changes in `config/jarvis.local.toml`, which Git
ignores and which only needs the keys you change:

```toml
[assistant]
user_title = "sir"

[tts]
voice = "af_heart"          # default is bm_george

[audio]
input = "device:USB"        # part of a device name, or its index
output = "default"
```

List audio devices with `core\.venv\Scripts\python core\scripts\try_voice.py devices`.

**Microphone:** it must be plugged into a recording jack or port that Windows detects. Check that it
shows up under Settings > System > Sound > Input. Without one, push-to-talk reports an error and the
speech recognition model is not loaded. You can test voice input with a recording:
`input = "wav:C:/path/to/question.wav"`.

## Measured performance

On the test machine (Ryzen 5 5600GT, 16 GB single-channel RAM, browsers open):

| | |
|---|---|
| Time to first token | 0.86 s median |
| Generation | 9-11 tokens/s |
| Time until it starts speaking | 3.4 s median (4.2 s with `-Backend cpu`) |
| Voice question from a WAV file | transcript 0.2 s after speech ends; spoken answer after 3.0-3.8 s |
| Startup | about 22 s cold, 6-9 s warm |
| RAM | about 3.6 GB (llama-server 2.2, core 1.2, UI 0.2); about 2.4 GB with `-Backend cpu`; speech recognition adds about 0.6 GB |

Details and method: [docs/architecture.md](docs/architecture.md) and [docs/benchmarks/](docs/benchmarks/README.md).

## Current limitations

* No wake word, interrupting by voice (barge-in), long-term memory or computer automation yet
* Voice input has not been tested with a live microphone
* The speech engine silently skips words it does not know, such as unusual names
* The 2B model is small: it can state wrong facts confidently and mix up pronouns. No internet access.
* RAM is tight on a 16 GB machine with many applications open
* The frameless desktop window cannot be resized with the mouse
* English only

## Roadmap

1. Live microphone support, voice activity detection and wake word, barge-in
2. Long-term memory
3. Safe computer actions (tools / MCP) with confirmation
4. Polish: tray icon, settings screen, lower memory use, custom pronunciations

## Project layout

| Path | Contents |
|---|---|
| [`core/`](core/README.md) | Python core: state machine, engines, WebSocket server, launcher, tests |
| [`ui/`](ui/README.md) | Orb UI (TypeScript, WebGL, Tauri 2) |
| [`protocol/`](protocol/README.md) | UI and core event protocol (JSON Schema) |
| [`docs/`](docs/architecture.md) | Architecture, decision records, benchmarks |
| `bench/` | Benchmark scripts |

Run the tests with `core\.venv\Scripts\python -m pytest core\tests`.

## Licence

[MIT](LICENSE). Downloaded models and tools keep their own licences.
