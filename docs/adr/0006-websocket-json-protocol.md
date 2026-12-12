# ADR-0006: Versioned JSON event protocol with an Origin allow-list

* Status: Accepted
* Date: 2026-12-12

## Context
The UI and core are separate processes developed independently
([ADR-0001](0001-python-core-tauri-ui.md)). They need a small, debuggable, evolvable contract.
WebSockets on localhost are reachable from any web page in the user's browser.

## Decision
* One WebSocket, one JSON object per text frame: `{type, id, ts, payload}` with `ts` in epoch ms.
* Message names from the original draft are kept (`state.changed`, `audio.level`,
  `transcript.partial|final`, `assistant.delta|done`, `error`, `hello`; `user.text`, `ptt.start|stop`,
  `cancel`). Additions are optional fields only (`turn_id`, `previous`, `finish_reason`, …).
* `protocol/schema/jarvis-protocol.schema.json` (JSON Schema 2020-12) is the source of truth;
  `protocol/README.md` is the spec; examples double as test fixtures; the core's runtime validator
  is tested against the schema.
* Versioning `MAJOR.MINOR` negotiated in `hello`: same MAJOR = compatible; receivers ignore unknown
  payload fields; MAJOR mismatch → `error{unsupported_version}` + close 4001.
* The core binds to `127.0.0.1` and rejects handshakes whose `Origin` is not allow-listed (Tauri,
  localhost dev servers, or no Origin for native clients).

## Consequences
* + Human-readable traffic; easy to debug with `jarvis-client` or browser devtools.
* + Audio stays inside the core (only RMS levels cross the wire at 30 Hz), so JSON is cheap enough.
* + Cross-site WebSocket hijacking is blocked before tools/actions exist.
* − If raw audio ever has to cross the boundary (e.g. browser mic capture), add binary frames in a
  MINOR version.
* − Origin checks do not stop local malware; a per-launch token is a Phase 5 hardening candidate.

## Alternatives considered
* **gRPC / protobuf** — stronger typing, but heavier tooling for a 13-message protocol and awkward in
  WebView JS.
* **Tauri IPC with the core as a sidecar via stdio** — ties the core to Tauri and blocks other clients.
* **HTTP + SSE** — two channels instead of one; WebSocket is simpler for bidirectional events.
