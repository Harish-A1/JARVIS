# ADR-0001: Python core process + Tauri 2 thin UI over a local WebSocket

* Status: Accepted
* Date: 2026-12-12

## Context
The assistant needs an audio/ML pipeline (VAD, STT, TTS, LLM client, later memory and tools) and a
visually rich UI (animated holographic orb). The best open-source speech tooling (sherpa-onnx,
ONNX Runtime, Silero VAD, Kokoro) has first-class Python bindings. Electron-class UIs cost
hundreds of MB of RAM, and only ~3 GB is free on the target PC.

## Decision
* **jarvis-core**: a Python 3.12 asyncio process that owns all logic: state machine, audio, engines,
  dialogue, later memory and the MCP tool router. It runs headless.
* **jarvis-ui**: a Tauri 2 app (system WebView2 + a WebGL shader orb) that is a *thin client*: it
  renders state and sends user input, nothing else.
* They talk over a single WebSocket on `127.0.0.1:8765` using the JSON protocol in `protocol/`
  ([ADR-0006](0006-websocket-json-protocol.md)).

## Consequences
* + Speech/ML work stays in the ecosystem where the libraries are; the UI stays in web tech that
  is good at shaders and animation.
* + Tauri uses the OS WebView2 (no bundled Chromium): ~100–200 MB instead of 300+ MB for Electron.
* + The core can be tested and driven without any UI (`jarvis-client`, pytest), and any other client
  (phone, CLI) can be added later.
* − Two runtimes and two build toolchains (Python, Rust/Node).
* − The UI must handle the core not running (reconnect loop); the core must tolerate several UIs.
* Phase 6 can have Tauri spawn the core as a sidecar so users start one app.

## Alternatives considered
* **All-Python UI (PySide/Qt, pygame)** — orb shaders and modern UI are harder; Qt adds ~100 MB.
* **Electron** — too heavy for a ~3 GB budget.
* **All-Rust core** — speech/ML bindings less mature; slower iteration for a learning project.
* **Core inside Tauri via Python embedding** — couples lifecycles and crash domains.
