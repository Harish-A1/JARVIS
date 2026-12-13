/**
 * JARVIS core <-> UI WebSocket protocol v1.1 — TypeScript mirror of
 * protocol/schema/jarvis-protocol.schema.json (the schema is the source of truth).
 * See protocol/README.md for semantics.
 */

export const PROTOCOL_VERSION = "1.1";

export type AssistantState = "idle" | "listening" | "thinking" | "speaking" | "error";

/** Common envelope. `ts` = integer milliseconds since Unix epoch (Date.now()). */
export interface Envelope<T extends string, P> {
  type: T;
  id: string;
  ts: number;
  payload: P;
}

type Empty = Record<string, never>;

// ---------------------------------------------------------------- core -> ui
export type CoreHello = Envelope<"hello", {
  protocol_version: string;
  /** Known: text_input, ptt, stt, tts, audio_level, cancel, demo. Ignore unknown. */
  capabilities: string[];
  server?: { name?: string; version?: string };
  backends?: Record<string, string>;
}>;
/** Sent on every transition and once as a snapshot (no `previous`) right after hello. */
export type StateChanged = Envelope<"state.changed", {
  state: AssistantState;
  previous?: AssistantState;
  turn_id?: string;
}>;
/** ~30 Hz. Linear RMS, full scale 1.0 (speech ≈ 0.02–0.3; apply your own gain/curve). */
export type AudioLevel = Envelope<"audio.level", { source: "mic" | "tts"; rms: number }>;
/** Replaces the previous partial. */
export type TranscriptPartial = Envelope<"transcript.partial", { text: string; turn_id?: string }>;
/** May be "" when nothing was recognised. */
export type TranscriptFinal = Envelope<"transcript.final", { text: string; turn_id?: string }>;
/** Append to the current reply. */
export type AssistantDelta = Envelope<"assistant.delta", { text: string; turn_id?: string }>;
export type AssistantDone = Envelope<"assistant.done", {
  text: string;
  turn_id?: string;
  finish_reason?: "stop" | "length" | "cancelled" | "error";
}>;
export type ErrorCode =
  | "invalid_message" | "unknown_type" | "unsupported_version" | "unauthorized" | "invalid_state"
  | "llm_unavailable" | "llm_error" | "stt_error" | "tts_error" | "audio_error" | "internal"
  | (string & {}); // unknown codes must be handled generically
export type ErrorMessage = Envelope<"error", {
  code: ErrorCode;
  message: string;
  fatal?: boolean;
  turn_id?: string;
  ref_id?: string;
}>;

/** Speech for this client follows as binary frames (PCM) until audio.end. */
export type AudioStart = Envelope<"audio.start", { format: "pcm_s16le"; rate: number; channels: number }>;
export type AudioEnd = Envelope<"audio.end", { cancelled?: boolean }>;

export type CoreToUi =
  | AudioStart | AudioEnd
  | CoreHello | StateChanged | AudioLevel | TranscriptPartial | TranscriptFinal
  | AssistantDelta | AssistantDone | ErrorMessage;

// ---------------------------------------------------------------- ui -> core
export type UiHello = Envelope<"hello", { client: string; protocol_version: string; auth?: { token: string }; capabilities?: string[] }>;
/** 1–8000 chars, must contain non-whitespace. */
export type UserText = Envelope<"user.text", { text: string }>;
export type PttStart = Envelope<"ptt.start", Empty>;
export type PttStop = Envelope<"ptt.stop", Empty>;
export type Cancel = Envelope<"cancel", Empty>;

export type UiToCore = UiHello | UserText | PttStart | PttStop | Cancel;
