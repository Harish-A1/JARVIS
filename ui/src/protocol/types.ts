// Internal, UI-side event model. The rest of the UI only ever sees these
// shapes; the wire format lives exclusively in ./adapter.ts so that protocol
// renames from the core only touch one file.

export type OrbState = "idle" | "listening" | "thinking" | "speaking" | "error";
export const ORB_STATES: readonly OrbState[] = ["idle", "listening", "thinking", "speaking", "error"];

export type AudioSource = "mic" | "tts";

/** Events coming from the core (or the mock core). */
export type CoreEvent =
  | { kind: "hello"; protocolVersion: string; capabilities: string[]; server?: string }
  | { kind: "state"; state: OrbState }
  /** rms = LINEAR RMS, full scale 1.0 (speech ~0.02-0.3), exactly as on the wire. */
  | { kind: "level"; source: AudioSource; rms: number }
  | { kind: "transcriptPartial"; text: string }
  | { kind: "transcriptFinal"; text: string }
  | { kind: "assistantDelta"; text: string }
  | { kind: "assistantDone"; text: string; finishReason?: "stop" | "length" | "cancelled" | "error" }
  | { kind: "error"; code: string; message: string; fatal?: boolean }
  /** Phone app only: speech for this device follows as binary frames. */
  | { kind: "audioStart"; rate: number }
  | { kind: "audioEnd"; cancelled: boolean };

/** Commands sent from the UI to the core. */
export type UiCommand =
  | { kind: "hello" }
  | { kind: "userText"; text: string }
  | { kind: "pttStart" }
  | { kind: "pttStop" }
  | { kind: "cancel" };

export type LinkStatus = "connecting" | "connected" | "disconnected" | "mock";

/** Anything that can deliver CoreEvents and accept UiCommands. */
export interface CoreLink {
  start(): void;
  stop(): void;
  send(cmd: UiCommand): void;
  onEvent(cb: (ev: CoreEvent) => void): void;
  onStatus(cb: (status: LinkStatus, detail?: string) => void): void;
}
