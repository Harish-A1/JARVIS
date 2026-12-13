// Wire <-> internal adapter for the core WebSocket protocol.
//
// Protocol v1.0 (canonical spec: protocol/README.md + schema in the repo root;
// ./jarvis-protocol.d.ts is a verbatim copy of protocol/typescript/).
// Every message: { type, id, ts (int epoch ms), payload (always an object) }.
// Unknown types and unknown payload fields are ignored, as the spec requires.
//
// If the core renames a message type or a field, change it HERE only:
//   - WIRE_IN  maps incoming wire `type` strings -> decoder
//   - WIRE_OUT maps internal command kinds -> wire `type` strings
//   - PROTOCOL_VERSION is what we announce in our hello

import type { UiToCore } from "./jarvis-protocol";
import { ORB_STATES, type AudioSource, type CoreEvent, type OrbState, type UiCommand } from "./types";

export const PROTOCOL_VERSION = "1.1";
export const CLIENT_NAME = "jarvis-ui/0.1";
/** WebSocket close code the core uses for a protocol MAJOR mismatch. */
export const CLOSE_UNSUPPORTED_VERSION = 4001;
/** Close code for a LAN client without the right pairing token. */
export const CLOSE_UNAUTHORIZED = 4003;

export interface WireMessage {
  type: string;
  id: string;
  ts: number;
  payload: Record<string, unknown>;
}

type Payload = Record<string, unknown>;
type Decoder = (p: Payload) => CoreEvent | null;

const str = (v: unknown, fallback = ""): string => (typeof v === "string" ? v : fallback);
const num = (v: unknown, fallback = 0): number => (typeof v === "number" && Number.isFinite(v) ? v : fallback);
const clamp01 = (v: number) => Math.min(1, Math.max(0, v));

function asState(v: unknown): OrbState | null {
  return typeof v === "string" && (ORB_STATES as readonly string[]).includes(v) ? (v as OrbState) : null;
}

const WIRE_IN: Record<string, Decoder> = {
  hello: (p) => ({
    kind: "hello",
    protocolVersion: str(p.protocol_version, "?"),
    capabilities: Array.isArray(p.capabilities) ? p.capabilities.filter((c): c is string => typeof c === "string") : [],
    server:
      p.server && typeof p.server === "object"
        ? [str((p.server as Payload).name), str((p.server as Payload).version)].filter(Boolean).join(" ")
        : undefined,
  }),
  "state.changed": (p) => {
    const state = asState(p.state);
    return state ? { kind: "state", state } : null;
  },
  "audio.level": (p) => {
    const source: AudioSource | null = p.source === "mic" || p.source === "tts" ? p.source : null;
    return source ? { kind: "level", source, rms: clamp01(num(p.rms)) } : null;
  },
  "transcript.partial": (p) => ({ kind: "transcriptPartial", text: str(p.text) }),
  "transcript.final": (p) => ({ kind: "transcriptFinal", text: str(p.text) }),
  "assistant.delta": (p) => ({ kind: "assistantDelta", text: str(p.text) }),
  "assistant.done": (p) => {
    const fr = p.finish_reason;
    const finishReason = fr === "stop" || fr === "length" || fr === "cancelled" || fr === "error" ? fr : undefined;
    return { kind: "assistantDone", text: str(p.text), finishReason };
  },
  "audio.start": (p) => ({ kind: "audioStart", rate: num(p.rate, 24000) }),
  "audio.end": (p) => ({ kind: "audioEnd", cancelled: p.cancelled === true }),
  error: (p) => ({ kind: "error", code: str(p.code, "unknown"), message: str(p.message), fatal: p.fatal === true }),
};

const WIRE_OUT: Record<UiCommand["kind"], string> = {
  hello: "hello",
  userText: "user.text",
  pttStart: "ptt.start",
  pttStop: "ptt.stop",
  cancel: "cancel",
};

let seq = 0;
function newId(): string {
  seq = (seq + 1) % 1e9;
  return `ui-${Date.now().toString(36)}-${seq.toString(36)}`;
}

/** Decode one raw WebSocket text frame. Returns null (and never throws) for junk. */
export function decode(raw: string): CoreEvent | null {
  let msg: unknown;
  try {
    msg = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!msg || typeof msg !== "object") return null;
  const { type, payload } = msg as Partial<WireMessage>;
  if (typeof type !== "string") return null;
  const dec = WIRE_IN[type];
  if (!dec) return null;
  return dec(payload && typeof payload === "object" ? (payload as Payload) : {});
}

/** Encode an internal command as a wire message (object form, not yet stringified). */
export function encode(cmd: UiCommand): UiToCore {
  let payload: Payload = {};
  switch (cmd.kind) {
    case "hello":
      payload = { client: CLIENT_NAME, protocol_version: PROTOCOL_VERSION };
      break;
    case "userText":
      payload = { text: cmd.text };
      break;
    case "pttStart":
    case "pttStop":
    case "cancel":
      break;
  }
  return { type: WIRE_OUT[cmd.kind], id: newId(), ts: Date.now(), payload } as UiToCore;
}

/** Encode a core->ui event as a wire message. Used by the mock core and tests. */
export function encodeEvent(ev: CoreEvent): WireMessage {
  const base = { id: newId(), ts: Date.now() };
  switch (ev.kind) {
    case "hello":
      return { ...base, type: "hello", payload: { protocol_version: ev.protocolVersion, capabilities: ev.capabilities, server: { name: ev.server ?? "mock" } } };
    case "state":
      return { ...base, type: "state.changed", payload: { state: ev.state } };
    case "level":
      return { ...base, type: "audio.level", payload: { source: ev.source, rms: ev.rms } };
    case "transcriptPartial":
      return { ...base, type: "transcript.partial", payload: { text: ev.text } };
    case "transcriptFinal":
      return { ...base, type: "transcript.final", payload: { text: ev.text } };
    case "assistantDelta":
      return { ...base, type: "assistant.delta", payload: { text: ev.text } };
    case "assistantDone":
      return { ...base, type: "assistant.done", payload: { text: ev.text, ...(ev.finishReason ? { finish_reason: ev.finishReason } : {}) } };
    case "audioStart":
      return { ...base, type: "audio.start", payload: { format: "pcm_s16le", rate: ev.rate, channels: 1 } };
    case "audioEnd":
      return { ...base, type: "audio.end", payload: { cancelled: ev.cancelled } };
    case "error":
      return { ...base, type: "error", payload: { code: ev.code, message: ev.message, ...(ev.fatal ? { fatal: true } : {}) } };
  }
}
