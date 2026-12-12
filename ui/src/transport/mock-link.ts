// Built-in mock core: no jarvis-core process needed.
//
// - "auto" mode loops a scripted demo: idle -> listening (partials + mic
//   levels) -> thinking -> speaking (streamed deltas + tts levels) -> idle, with
//   an occasional error state.
// - Responds to the same UI commands as the real core (user.text, ptt.start,
//   ptt.stop, cancel), so the input bar and PTT button work in mock mode.
// - setManualState() pins a state (keys 1-5) for screenshots / tuning.
//
// Every event is round-tripped through the wire adapter (encodeEvent ->
// JSON -> decode) so mock mode also exercises the protocol code.

import { decode, encodeEvent } from "../protocol/adapter";
import type { CoreEvent, CoreLink, LinkStatus, OrbState, UiCommand } from "../protocol/types";

const SCRIPT: { q: string; a: string }[] = [
  {
    q: "Run a quick diagnostic on the orb renderer.",
    a: "Diagnostics complete. The orb is rendering at thirty frames per second and dropping to ten when idle, comfortably inside the integrated GPU budget.",
  },
  {
    q: "Remind me what we're building.",
    a: "A local-first assistant: speech in, speech out, a language model in between, and this rather handsome orb to keep you company.",
  },
  {
    q: "What's the weather looking like this afternoon?",
    a: "I'm not connected to any weather service yet. Once tools are wired up, I'll be able to check that for you.",
  },
];

class Cancelled extends Error {}

export class MockLink implements CoreLink {
  private eventCbs: ((ev: CoreEvent) => void)[] = [];
  private statusCbs: ((s: LinkStatus, d?: string) => void)[] = [];
  private gen = 0; // bumped to cancel the running script
  private levelTimer: number | undefined;
  private levelSource: "mic" | "tts" | null = null;
  private levelT0 = 0;
  private scriptIdx = 0;
  private cycle = 0;
  private running = false;
  private auto: boolean;
  private pttWords: string[] = [];
  private pttDone: (() => void) | null = null;

  constructor(opts: { auto?: boolean } = {}) {
    this.auto = opts.auto ?? true;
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
    for (const cb of this.statusCbs) cb("mock", this.auto ? "demo loop" : "manual");
    this.emit({ kind: "hello", protocolVersion: "1.0", capabilities: ["text_input", "ptt", "audio_level", "cancel", "demo"], server: "jarvis-ui built-in mock" });
    this.emit({ kind: "state", state: "idle" });
    this.levelTimer = window.setInterval(() => this.tickLevel(), 33); // ~30 Hz like the real core
    if (this.auto) void this.run(() => this.demoLoop());
  }

  stop() {
    this.running = false;
    this.gen++;
    window.clearInterval(this.levelTimer);
    this.levelSource = null;
  }

  /** Pin a state (manual mode). Stops the demo loop. */
  setManualState(state: OrbState) {
    this.auto = false;
    this.gen++;
    this.setState(state);
    if (state === "error") this.emit({ kind: "error", code: "mock_error", message: "(mock) pinned error state" });
  }

  setAuto(on: boolean) {
    this.auto = on;
    this.gen++;
    this.setState("idle");
    if (on) void this.run(() => this.demoLoop());
  }

  send(cmd: UiCommand) {
    if (!this.running) return;
    switch (cmd.kind) {
      case "hello":
        break;
      case "cancel":
        this.gen++;
        this.setState("idle");
        if (this.auto) void this.run(() => this.demoLoop(4000));
        break;
      case "userText":
        void this.run(async () => {
          await this.answer(`(mock) You said "${cmd.text}". ${SCRIPT[this.scriptIdx++ % SCRIPT.length].a}`);
          if (this.auto) await this.demoLoop(5000);
        });
        break;
      case "pttStart":
        void this.run(() => this.pttTurn());
        break;
      case "pttStop":
        this.pttDone?.();
        break;
    }
  }

  // ---- script plumbing ----------------------------------------------------

  private emit(ev: CoreEvent) {
    // Round-trip through the real wire format.
    const decoded = decode(JSON.stringify(encodeEvent(ev)));
    if (decoded) for (const cb of this.eventCbs) cb(decoded);
  }

  private setState(state: OrbState) {
    const next = state === "listening" ? "mic" : state === "speaking" ? "tts" : null;
    if (this.levelSource && this.levelSource !== next) this.emit({ kind: "level", source: this.levelSource, rms: 0 }); // spec: final 0
    this.levelSource = next;
    this.levelT0 = performance.now();
    this.emit({ kind: "state", state });
  }

  /** Run a script, cancelling whatever was running before. */
  private async run(fn: () => Promise<void>) {
    this.gen++;
    try {
      await fn();
    } catch (e) {
      if (!(e instanceof Cancelled)) throw e;
    }
  }

  private sleep(ms: number): Promise<void> {
    const g = this.gen;
    return new Promise((resolve, reject) =>
      window.setTimeout(() => (g === this.gen && this.running ? resolve() : reject(new Cancelled())), ms),
    );
  }

  // ---- scenarios ------------------------------------------------------------

  private async demoLoop(firstIdleMs = 3500) {
    await this.sleep(firstIdleMs);
    for (;;) {
      const turn = SCRIPT[this.scriptIdx++ % SCRIPT.length];
      await this.listen(turn.q);
      if (++this.cycle % 3 === 0) {
        this.setState("thinking");
        await this.sleep(1400);
        this.setState("error");
        this.emit({ kind: "error", code: "llm_unavailable", message: "(mock) llama-server did not respond in time" });
        await this.sleep(1500); // spec: error -> idle after ~1.5 s
        this.setState("idle");
      } else {
        await this.answer(turn.a);
      }
      await this.sleep(4000);
    }
  }

  private async listen(text: string) {
    this.setState("listening");
    await this.sleep(500);
    const words = text.split(" ");
    for (let i = 1; i <= words.length; i++) {
      this.emit({ kind: "transcriptPartial", text: words.slice(0, i).join(" ") });
      await this.sleep(230 + Math.random() * 120);
    }
    await this.sleep(400);
    this.emit({ kind: "transcriptFinal", text });
  }

  private async pttTurn() {
    const text = SCRIPT[this.scriptIdx++ % SCRIPT.length].q;
    const words = text.split(" ");
    this.pttWords = [];
    this.setState("listening");
    let released = false;
    const done = new Promise<void>((r) => (this.pttDone = () => ((released = true), r())));
    // Emit partials until the user releases PTT (or we run out of words).
    for (const w of words) {
      await Promise.race([this.sleep(280 + Math.random() * 100), done]);
      if (released) break;
      this.pttWords.push(w);
      this.emit({ kind: "transcriptPartial", text: this.pttWords.join(" ") });
    }
    if (!released) await done;
    this.pttDone = null;
    const finalText = this.pttWords.length ? this.pttWords.join(" ") : "(nothing heard)";
    this.emit({ kind: "transcriptFinal", text: finalText });
    await this.answer(SCRIPT[(this.scriptIdx - 1) % SCRIPT.length].a);
  }

  private async answer(text: string) {
    this.setState("thinking");
    await this.sleep(1000 + Math.random() * 800);
    // Text streams faster than speech, like a real LLM + TTS pipeline; speech
    // (state -> speaking) starts after the first few words, before assistant.done.
    const words = text.split(" ");
    const speakMs = words.length * 260;
    let t0 = performance.now();
    let acc = "";
    for (const [i, w] of words.entries()) {
      if (i === 5 || (i === words.length - 1 && i < 5)) {
        this.setState("speaking");
        t0 = performance.now();
      }
      const piece = (acc ? " " : "") + w;
      acc += piece;
      this.emit({ kind: "assistantDelta", text: piece });
      await this.sleep(70 + Math.random() * 60);
    }
    this.emit({ kind: "assistantDone", text: acc, finishReason: "stop" });
    const left = speakMs - (performance.now() - t0);
    if (left > 0) await this.sleep(left);
    this.setState("idle");
  }

  // ---- synthetic audio levels ---------------------------------------------

  private tickLevel() {
    if (!this.levelSource) return;
    const t = (performance.now() - this.levelT0) / 1000;
    // Speech-like envelope: ~4.5 Hz syllables, slower word gating, noise.
    const syll = Math.pow(0.5 + 0.5 * Math.sin(t * Math.PI * 2 * 4.5 + Math.sin(t * 1.7) * 2), 1.6);
    const word = 0.55 + 0.45 * Math.sin(t * Math.PI * 2 * 0.6 + 1.3);
    const gate = Math.sin(t * 1.3) + Math.sin(t * 2.9) > -1.2 ? 1 : 0.08; // occasional pauses
    const base = this.levelSource === "mic" ? 0.8 : 0.9;
    const v = Math.min(1, base * syll * word * gate + Math.random() * 0.06); // perceptual 0..1
    // Protocol v1.0 sends LINEAR RMS (speech ~0.02-0.3): map -48..-8 dBFS.
    const rms = Math.pow(10, (v * 40 - 48) / 20);
    this.emit({ kind: "level", source: this.levelSource, rms: Number(rms.toFixed(4)) });
  }
}
