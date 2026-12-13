// WebSocket link to jarvis-core with automatic reconnect.
//
// - Exponential backoff with jitter (0.5 s -> 8 s) while the core is absent.
// - Sends our hello on every (re)connect.
// - Commands sent while disconnected are dropped (not queued): a stale
//   "ptt.start" replayed seconds later would be worse than losing it.
// - A protocol MAJOR mismatch (fatal unsupported_version error / close 4001)
//   stops reconnecting: retrying cannot succeed until one side is updated.

import { CLOSE_UNAUTHORIZED, CLOSE_UNSUPPORTED_VERSION, decode, encode } from "../protocol/adapter";
import type { CoreEvent, CoreLink, LinkStatus, UiCommand } from "../protocol/types";

const MIN_BACKOFF_MS = 500;
const MAX_BACKOFF_MS = 8000;

export class WsLink implements CoreLink {
  private ws: WebSocket | null = null;
  private eventCbs: ((ev: CoreEvent) => void)[] = [];
  private statusCbs: ((s: LinkStatus, d?: string) => void)[] = [];
  private backoff = MIN_BACKOFF_MS;
  private timer: number | undefined;
  private running = false;
  private attempts = 0;
  private fatal: string | null = null;

  private unauthorizedCb: (() => void) | null = null;

  private binaryCb: ((pcm: ArrayBuffer) => void) | null = null;

  /** `audio`: this device records and plays speech itself (phone app). */
  constructor(private readonly url: string, private readonly token?: string, private readonly audio = false) {}

  onBinary(cb: (pcm: ArrayBuffer) => void) {
    this.binaryCb = cb;
  }

  sendBinary(pcm: ArrayBuffer) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(pcm);
  }

  /** The core refused the pairing code (LAN only). The link stops retrying. */
  onUnauthorized(cb: () => void) {
    this.unauthorizedCb = cb;
  }

  onEvent(cb: (ev: CoreEvent) => void) {
    this.eventCbs.push(cb);
  }
  onStatus(cb: (s: LinkStatus, d?: string) => void) {
    this.statusCbs.push(cb);
  }

  start() {
    if (this.running) return;
    this.running = true;
    this.connect();
  }

  stop() {
    this.running = false;
    window.clearTimeout(this.timer);
    if (this.ws) {
      this.ws.onclose = null;
      this.ws.close();
      this.ws = null;
    }
    this.emitStatus("disconnected", "stopped");
  }

  send(cmd: UiCommand) {
    if (this.ws?.readyState !== WebSocket.OPEN) return;
    const msg = encode(cmd);
    const auth = cmd.kind === "hello" && this.token ? { token: this.token } : undefined;
    const extra = {
      ...(auth ? { auth } : {}),
      ...(cmd.kind === "hello" && this.audio ? { capabilities: ["audio_stream"] } : {}),
    };
    this.ws.send(JSON.stringify({ ...msg, payload: { ...msg.payload, ...extra } }));
  }

  private emitStatus(s: LinkStatus, d?: string) {
    for (const cb of this.statusCbs) cb(s, d);
  }

  private connect() {
    if (!this.running) return;
    this.attempts++;
    this.emitStatus("connecting", this.attempts > 1 ? `retry #${this.attempts - 1}` : undefined);
    let ws: WebSocket;
    try {
      ws = new WebSocket(this.url);
    } catch (e) {
      this.scheduleReconnect(String(e));
      return;
    }
    this.ws = ws;
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      this.backoff = MIN_BACKOFF_MS;
      this.attempts = 0;
      this.emitStatus("connected", this.url);
      this.send({ kind: "hello" });
    };
    ws.onmessage = (m) => {
      if (typeof m.data !== "string") {
        this.binaryCb?.(m.data as ArrayBuffer);
        return;
      }
      const ev = decode(m.data);
      if (!ev) return;
      if (ev.kind === "error" && ev.fatal && ev.code === "unsupported_version") this.fatal = ev.message || ev.code;
      for (const cb of this.eventCbs) cb(ev);
    };
    ws.onclose = (e) => {
      this.ws = null;
      if (e.code === CLOSE_UNAUTHORIZED) {
        this.running = false;
        this.emitStatus("disconnected", "not paired");
        this.unauthorizedCb?.();
        return;
      }
      if (e.code === CLOSE_UNSUPPORTED_VERSION || this.fatal) {
        this.running = false;
        this.emitStatus("disconnected", `protocol version mismatch (${this.fatal ?? "close 4001"}); not retrying`);
        return;
      }
      this.scheduleReconnect(e.reason || `code ${e.code}`);
    };
    // onerror is always followed by onclose; nothing to do here.
  }

  private scheduleReconnect(reason: string) {
    if (!this.running) return;
    const delay = this.backoff * (0.75 + Math.random() * 0.5);
    this.backoff = Math.min(MAX_BACKOFF_MS, this.backoff * 2);
    this.emitStatus("disconnected", `${reason}; retry in ${(delay / 1000).toFixed(1)} s`);
    this.timer = window.setTimeout(() => this.connect(), delay);
  }
}
