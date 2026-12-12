# jarvis-ui: orb UI (Phase 0 prototype)

A thin Tauri 2 desktop client for JARVIS: a WebGL holographic orb that shows what the
assistant is doing, a collapsible transcript, a text box and a push-to-talk button. It talks to
`jarvis-core` over `ws://127.0.0.1:8765` using **protocol v1.0** (`protocol/README.md`).

```
┌─────────────────────────────┐
│ J.A.R.V.I.S ● demo  DEMO ☰ –×│  frameless title bar (drag anywhere on it or on the orb)
│           THINKING          │
│        ╭───────────╮        │
│       (   WebGL orb )       │  idle / listening / thinking / speaking / error
│        ╰───────────╯        │  reacts to audio.level (mic or tts)
│     live partial transcript │
├─────────────────────────────┤
│  transcript (Ctrl+B)        │  collapsible
├─────────────────────────────┤
│ (🎙)  Type a message…    (➤) │  hold 🎙 or Space = push-to-talk
└─────────────────────────────┘
```

## Running it

Prerequisites (all present on the dev machine): Node 20+ (tested on 26), Rust stable with the MSVC
toolchain (tested 1.98), VS 2022 C++ build tools, WebView2 runtime (ships with Windows 11).

```powershell
cd ui
npm install                         # vite, typescript, @tauri-apps/cli: dev-only, nothing at runtime

# 1. Browser only: fastest loop, no Rust build. Open the printed URL in Edge or Chrome.
npm run dev                         # http://127.0.0.1:5173/?mock=1  (demo mode)
                                    # http://127.0.0.1:5173/         (real core, auto-reconnect)

# 2. Desktop app, dev mode (debug Rust build + Vite HMR)
$env:CARGO_BUILD_JOBS = 2           # keep RAM in check on the 16 GB machine
$env:JARVIS_UI_MOCK = 1             # optional: start in demo mode
npm run tauri:dev

# 3. Desktop app, release exe (no installer)
npm run tauri:build                 # -> src-tauri/target/release/jarvis-ui.exe
.\src-tauri\target\release\jarvis-ui.exe --mock
```

The Rust build goes to the normal `ui/src-tauri/target/` folder (about 2 GB, git-ignored);
`scripts/run-jarvis.ps1` picks up the release exe from there automatically.

### Demo / mock mode

No core needed. Turn it on with any of:

* the **DEMO** button in the title bar (remembered in localStorage)
* `?mock=1` in the browser, or `--mock` / `JARVIS_UI_MOCK=1` for the desktop app

The built-in mock core loops a scripted conversation (idle → listening with partial transcripts
and mic levels → thinking → speaking with streamed text and TTS levels → idle, plus an error turn
every third cycle). It also answers typed text, push-to-talk and Esc (cancel). Every mock
event is serialised to the v1.0 wire format and decoded again, so mock mode exercises the
protocol adapter as well.

| Key | Action |
|---|---|
| hold **Space** / hold 🎙 | push-to-talk (`ptt.start` / `ptt.stop`) |
| **Enter** | send typed text (`user.text`) |
| **Esc** | leave the text box; press again to cancel (`cancel`) |
| **1**–**5** | mock only: pin idle / listening / thinking / speaking / error |
| **0** | mock only: resume the demo loop |
| **Ctrl+B** | toggle transcript panel |
| **F3** | perf overlay (fps, JS ms/frame, canvas size, heap) |

### Testing the real WebSocket path without the Python core

`tools/mock-core-server.mjs` is a dependency-free WebSocket server that speaks v1.0. It sends
hello and a state snapshot on connect, handles text, PTT and cancel, sends linear-RMS levels with
a final 0, and replies to a major-version mismatch with a fatal `unsupported_version` error and
close code 4001. It logs every message the UI sends.

```powershell
node tools/mock-core-server.mjs            # ws://127.0.0.1:8765
node tools/mock-core-server.mjs --demo     # also loops a demo conversation
```

### Options

| Browser URL param | Desktop flag / env | Meaning |
|---|---|---|
| `?mock=1` / `?mock=0` | `--mock` / `--no-mock`, `JARVIS_UI_MOCK` | demo mode on/off |
| `?core=ws://…` | `--core=ws://…`, `JARVIS_CORE_URL` | core URL (default `ws://127.0.0.1:8765`) |
| `?state=thinking` | `--state=thinking`, `JARVIS_UI_STATE` | pin a state (implies mock) |
| `?stats=1` | `--stats` | show the perf overlay |
| | `--opaque` | opaque background instead of a transparent window |
| `?dpr=1.5` | | devicePixelRatio cap (default 1.5) |
| `?scale=0.75` | | extra render scale for weaker GPUs |
| `?idlefps=10` | | idle frame rate (0 = only render on change) |
| `?panel=0` | | start with the transcript collapsed |

## Layout

```
ui/
├── index.html, src/styles.css
├── src/main.ts                 app controller: link selection, events → orb/transcript, input
├── src/orb/shaders.ts          GLSL ES 1.00 fragment shader (sphere, rings, ripples, bars, glitch)
├── src/orb/orb.ts              renderer: state presets, smooth blending, audio envelope, frame governor
├── src/protocol/types.ts       internal event model (the rest of the UI only sees this)
├── src/protocol/adapter.ts     wire ⇄ internal mapping: the ONLY file that knows message names
├── src/protocol/jarvis-protocol.d.ts   verbatim copy of protocol/typescript/ (v1.0)
├── src/transport/ws-link.ts    WebSocket + reconnect (0.5 → 8 s backoff, jitter; stops on 4001)
├── src/transport/mock-link.ts  built-in demo core
├── src/ui/transcript.ts        bounded transcript DOM (200 entries)
├── src/ui/host.ts              tiny Tauri bridge via window.__TAURI__ (no @tauri-apps/api dep)
├── src-tauri/                  Rust host: window config, CSP, capabilities, launch_flags command
└── tools/                      mock-core-server.mjs, make-icons.mjs (procedural app icon)
```

## The orb

Everything is drawn by one fragment shader on one full-screen triangle, analytically, with no
textures, no extra passes and no depth buffer:

* **Sphere**: analytic ray–sphere hit, fresnel rim, a rotating lat/long grid, domain-warped fbm
  plasma, scanlines, and an inner core that brightens with TTS level.
* **3 orbital rings**: analytic ray–plane intersection with tilted, precessing planes. The half
  behind the sphere is dimmed, and each ring carries a comet with a trailing tail.
* **Per-state effects**, all blended continuously:

| State | Palette | Signature |
|---|---|---|
| idle | cyan/indigo, dim | slow breathing, slow grid drift; drops to 10 fps once settled |
| listening | teal | ripples radiate outward, rim wobble and ripple strength follow the **mic** level |
| thinking | amber + cyan | rings and comets speed up, dashed arcs chase, a scan band sweeps the sphere |
| speaking | ice blue/white | 96-bar radial equaliser and a pulsing core driven by the **tts** level |
| error | red | band displacement glitch, flicker, rings break into fragments |

All parameters ease toward the target state's preset (τ ≈ 0.28 s), and rotation phases are
integrated on the CPU, so speed changes never jump. The wire level is linear RMS
(speech ≈ 0.02–0.3), so it is mapped to dB (−48…−8 dBFS → 0…1) and smoothed with a fast attack
(45 ms) and slow release (220 ms). Levels go stale after 300 ms.

### Performance policy

The LLM shares this iGPU and its single-channel memory bandwidth, so the UI tries to stay out of
the way:

* **30 fps** in active states and during transitions; **10 fps** in idle once the transition has
  settled; **paused** (no timers, no rAF) when the document is hidden or the window is minimised.
* Frames are paced with `setTimeout` and then one `requestAnimationFrame` for vsync. That avoids
  waking up 60 times a second just to skip frames.
* Backing store = CSS size × min(devicePixelRatio, 1.5) × renderScale. The canvas is a square
  that only covers the orb area, not the whole window.
* WebGL context: `antialias:false, depth:false, stencil:false, powerPreference:"low-power"`.
* CSS avoids `backdrop-filter` and big shadows over the canvas (they would re-blur every frame).

## Measured resource usage

Measured on 2026-12-12 on the target machine (Ryzen 5 5600GT, Vega 7 iGPU, 16 GB single-channel
DDR4, Windows 11, WebView2 158). Setup: release exe, default 420×680 window, `--mock --state=<s>
--opaque`, 8 s warm-up then a 15 s sample. Figures are summed over the whole process tree: the
`jarvis-ui.exe` host plus 6 `msedgewebview2.exe` processes (browser, GPU, renderer, utilities).
GPU % is the Windows "GPU Engine 3D" utilisation counter for those processes. It was a quick
reading while browsers and benchmarks were also running, not a full profile.

| State | Rendered fps | CPU (% of whole machine) | CPU (% of one core) | GPU 3D | Private bytes | Working set* |
|---|---|---|---|---|---|---|
| idle (settled) | 10 | 0.45 % | 5.4 % | ~1 % | 184 MB | 376 MB |
| listening | 30 | 0.85 % | 10.2 % | ~3 % | 178 MB | 369 MB |
| thinking | 30 | 1.8 % | 21.9 % | ~3 % | 189 MB | 377 MB |
| speaking | 30 | 1.7 % | 20.7 % | ~2 % | 202 MB | 388 MB |
| error | 30 | 0.9 % | 10.8 % | ~1.6 % | 179 MB | 369 MB |
| idle, minimised | 0 (paused) | 0.25 % | 3.0 % | 0 % | 177 MB | 367 MB |
| speaking, minimised | 0 (paused) | 0.23 % | 2.8 % | 0 % | 189 MB | 378 MB |

\* Working set double-counts pages shared between the WebView2 processes. **Private bytes
(~180–200 MB) is the better "RAM cost" figure.** Almost all of it is the WebView2 runtime itself:
the JS heap is ~2 MB, the frontend bundle is 30 KB of JS plus 5 KB of CSS, and `jarvis-ui.exe` is
3.7 MB.

The F3 overlay in the packaged app confirms the frame governor: 10.0 / 10 fps in settled idle and
30.0 / 30 while speaking, on a 331×331 backing store at DPR 1, at about 0.25 ms of JS per frame.
The thinking and speaking CPU figures include the built-in mock generating 30 Hz audio levels and
the WebView2 GPU process's driver overhead. To cut cost further: `?idlefps=0` (idle renders
only on change), `?scale=0.75`, or a smaller window.

Build cost on this machine: a clean release build took **10 min 06 s** with
`CARGO_BUILD_JOBS=2` (about 405 crates), and an incremental rebuild after frontend or
`main.rs` changes took **44 s**. The target dir is about 2 GB, so keep it on D:.

## Protocol notes

* All message names and fields live in `src/protocol/adapter.ts` (`WIRE_IN` / `WIRE_OUT`). A
  rename is a one-line change there.
* The decoder follows v1.0: unknown types and payload fields are ignored, and optional fields
  (`finish_reason`, `fatal`, `server`) are surfaced. It decodes every file in
  `protocol/examples/core-to-ui/`, and outgoing messages have the same shape as
  `protocol/examples/ui-to-core/`.
* `assistant.done {finish_reason:"cancelled"}` marks the bubble as interrupted. A fatal
  `unsupported_version` error or close code 4001 stops reconnecting, and the reason is shown in the
  status tooltip.
* Origins: the Vite dev server (`http://127.0.0.1:5173`) and the packaged app
  (`http://tauri.localhost` on Windows) are both on the core's default allow-list.
* The CSP only allows `ws://127.0.0.1:*` and `ws://localhost:*` for `connect-src`.

## Open issues / next steps

* **Not yet tested against the real jarvis-core.** It was tested against the built-in mock,
  `tools/mock-core-server.mjs` and the v1.0 example fixtures. Mic levels are synthetic because
  there is no working microphone in this phase.
* **`npm run tauri:dev` (debug build) was not run here** to save a second ~10-minute full
  compile. Only the release build was verified. The dev config is the standard Tauri setup
  (`devUrl` = the Vite server on 127.0.0.1:5173).
* Frameless with `shadow:false` means **no resize borders and no snap**. The window can be moved
  by dragging the title bar or the orb, but not resized with the mouse. Tauri's resize regions or a
  custom grip would fix this. The transparent window also does not click through its empty areas.
* `turn_id` is parsed by the spec but ignored by the UI. That is fine because the core never
  interleaves turns, but late events from a cancelled turn would still render.
* The decoder is lenient. It accepts an empty `assistant.delta`, a `hello` with no version and an
  `rms` outside 0..1 (clamped), all of which the schema calls invalid. This is harmless for display.
* There is no installer (`bundle.active=false`), no window position or size persistence, and no
  tray icon or global hotkey yet.
* GPU memory per process was not measured. The GPU % is a coarse counter reading.
* Polish ideas: an FFT-style speaking visual once the core sends spectra, a
  `prefers-reduced-motion` mode, a font fallback check on other machines, and automated tests for
  `adapter.ts` against `protocol/examples` (checked by hand so far).
