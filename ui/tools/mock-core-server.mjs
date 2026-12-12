#!/usr/bin/env node
// Stand-in for jarvis-core: a dependency-free WebSocket server that speaks
// protocol v1.0 (see protocol/README.md). Use it to exercise the UI's real WebSocket path
// (reconnect, hello handshake, outgoing commands) without the Python core.
//
//   node tools/mock-core-server.mjs [--port 8765] [--demo] [--quiet]
//
//   --demo   loop a scripted conversation even without user input
//   --quiet  don't log audio.level traffic
//
// It logs every message received from the UI, so it doubles as a protocol
// inspector for whoever implements the real core.
import { createServer } from "node:http";
import { createHash } from "node:crypto";

const args = process.argv.slice(2);
const PORT = Number(args[args.indexOf("--port") + 1]) || 8765;
const DEMO = args.includes("--demo");
const QUIET = args.includes("--quiet");
const GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

// ---- minimal RFC 6455 framing --------------------------------------------------

function sendFrame(sock, text) {
  const payload = Buffer.from(text, "utf8");
  const n = payload.length;
  const head = n < 126 ? Buffer.from([0x81, n]) : n < 65536 ? Buffer.alloc(4) : Buffer.alloc(10);
  if (n >= 126 && n < 65536) {
    head[0] = 0x81; head[1] = 126; head.writeUInt16BE(n, 2);
  } else if (n >= 65536) {
    head[0] = 0x81; head[1] = 127; head.writeBigUInt64BE(BigInt(n), 2);
  }
  sock.write(Buffer.concat([head, payload]));
}

function frameParser(onText, onClose, onPing) {
  let buf = Buffer.alloc(0);
  return (chunk) => {
    buf = Buffer.concat([buf, chunk]);
    for (;;) {
      if (buf.length < 2) return;
      const op = buf[0] & 0x0f;
      const masked = (buf[1] & 0x80) !== 0;
      let len = buf[1] & 0x7f;
      let off = 2;
      if (len === 126) { if (buf.length < 4) return; len = buf.readUInt16BE(2); off = 4; }
      else if (len === 127) { if (buf.length < 10) return; len = Number(buf.readBigUInt64BE(2)); off = 10; }
      const maskOff = off;
      if (masked) off += 4;
      if (buf.length < off + len) return;
      const data = Buffer.from(buf.subarray(off, off + len));
      if (masked) for (let i = 0; i < len; i++) data[i] ^= buf[maskOff + (i & 3)];
      buf = buf.subarray(off + len);
      if (op === 0x1) onText(data.toString("utf8"));
      else if (op === 0x8) return onClose();
      else if (op === 0x9) onPing(data);
    }
  };
}

// ---- protocol helpers ------------------------------------------------------------

let seq = 0;
const msg = (type, payload = {}) => JSON.stringify({ type, id: `core-${++seq}`, ts: Date.now(), payload });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const QA = [
  ["Run a quick diagnostic on the orb renderer.", "All systems nominal. This message came over a real WebSocket from the mock core server."],
  ["Remind me what we're building.", "A local-first assistant with a speech pipeline, a local language model and this orb as its face."],
];

class Session {
  constructor(sock) {
    this.sock = sock;
    this.gen = 0;
    this.levelTimer = null;
    this.alive = true;
    this.qa = 0;
  }
  send(type, payload) {
    if (!this.alive) return;
    if (!(QUIET && type === "audio.level")) console.log("→", type, JSON.stringify(payload));
    sendFrame(this.sock, msg(type, payload));
  }
  state(s) {
    clearInterval(this.levelTimer);
    if (this.levelSource) this.send("audio.level", { source: this.levelSource, rms: 0 }); // final 0
    this.levelSource = null;
    const prev = this.cur;
    this.cur = s;
    this.send("state.changed", prev ? { state: s, previous: prev } : { state: s });
    const source = s === "listening" ? "mic" : s === "speaking" ? "tts" : null;
    if (source) {
      this.levelSource = source;
      const t0 = Date.now();
      this.levelTimer = setInterval(() => {
        const t = (Date.now() - t0) / 1000;
        const v = Math.min(1, 0.85 * Math.pow(0.5 + 0.5 * Math.sin(t * 28 + Math.sin(t * 1.7) * 2), 1.6) * (0.6 + 0.4 * Math.sin(t * 3.8)) + Math.random() * 0.05);
        const rms = Math.pow(10, (v * 40 - 48) / 20); // linear RMS, speech-like range
        this.send("audio.level", { source, rms: Number(rms.toFixed(4)) });
      }, 33);
    }
  }
  async guard(fn) {
    const g = ++this.gen;
    const check = () => { if (g !== this.gen || !this.alive) throw new Error("cancelled"); };
    try { await fn(check); } catch (e) { if (e.message !== "cancelled") console.error(e); }
  }
  async answer(check, text) {
    this.state("thinking"); await sleep(1500); check();
    this.state("speaking");
    let acc = "";
    for (const w of text.split(" ")) {
      const piece = (acc ? " " : "") + w; acc += piece;
      this.send("assistant.delta", { text: piece });
      await sleep(90); check();
    }
    this.send("assistant.done", { text: acc, finish_reason: "stop" });
    await sleep(text.split(" ").length * 160); check();
    this.state("idle");
  }
  async listen(check, text) {
    this.state("listening");
    const words = text.split(" ");
    for (let i = 1; i <= words.length; i++) {
      await sleep(280); check();
      this.send("transcript.partial", { text: words.slice(0, i).join(" ") });
    }
    this.send("transcript.final", { text });
  }
  onMessage(raw) {
    let m;
    try { m = JSON.parse(raw); } catch { return console.log("← (invalid json)", raw); }
    console.log("←", m.type, JSON.stringify(m.payload ?? {}));
    switch (m.type) {
      case "hello": {
        const major = String(m.payload?.protocol_version ?? "").split(".")[0];
        if (major !== "1") {
          this.send("error", { code: "unsupported_version", message: `client protocol ${m.payload?.protocol_version}, core speaks 1.0`, fatal: true, ref_id: m.id });
          this.sock.end(Buffer.from([0x88, 2, 0x0f, 0xa1])); // close 4001
          return;
        }
        if (DEMO) this.demo();
        break;
      }
      case "user.text":
        this.guard((c) => this.answer(c, `You typed: "${m.payload?.text ?? ""}". ${QA[this.qa++ % QA.length][1]}`));
        break;
      case "ptt.start":
        this.guard(async (c) => {
          this.state("listening");
          this.pttText = QA[this.qa++ % QA.length][0];
          const words = this.pttText.split(" ");
          for (let i = 1; i <= words.length; i++) { await sleep(300); c(); this.send("transcript.partial", { text: words.slice(0, i).join(" ") }); }
        });
        break;
      case "ptt.stop":
        this.guard(async (c) => {
          this.send("transcript.final", { text: this.pttText ?? "" });
          await this.answer(c, QA[(this.qa - 1) % QA.length][1]);
        });
        break;
      case "cancel":
        this.gen++;
        this.state("idle");
        break;
    }
  }
  demo() {
    this.guard(async (c) => {
      for (let i = 0; ; i++) {
        await sleep(3000); c();
        const [q, a] = QA[i % QA.length];
        await this.listen(c, q);
        if (i % 3 === 2) {
          this.state("error");
          this.send("error", { code: "demo_error", message: "mock server demo error" });
          await sleep(2500); c();
          this.state("idle");
        } else await this.answer(c, a);
      }
    });
  }
  close() {
    this.alive = false;
    this.gen++;
    clearInterval(this.levelTimer);
  }
}

// ---- server ----------------------------------------------------------------------

const server = createServer((_, res) => res.writeHead(426).end("WebSocket only\n"));
server.on("upgrade", (req, sock) => {
  const key = req.headers["sec-websocket-key"];
  if (!key) return sock.destroy();
  const accept = createHash("sha1").update(key + GUID).digest("base64");
  sock.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
  sock.setNoDelay(true);
  console.log(`[mock-core] client connected (${req.headers.origin ?? "no origin"})`);
  const s = new Session(sock);
  // Spec: hello, then a state snapshot (no `previous`), immediately on connect.
  s.send("hello", { protocol_version: "1.0", capabilities: ["text_input", "ptt", "audio_level", "cancel", "demo"], server: { name: "mock-core-server", version: "0.1" } });
  s.state("idle");
  sock.on("data", frameParser(
    (t) => s.onMessage(t),
    () => { s.close(); sock.end(Buffer.from([0x88, 0])); },
    (d) => sock.write(Buffer.concat([Buffer.from([0x8a, d.length]), d])),
  ));
  sock.on("close", () => { s.close(); console.log("[mock-core] client disconnected"); });
  sock.on("error", () => s.close());
});
server.listen(PORT, "127.0.0.1", () => console.log(`[mock-core] listening on ws://127.0.0.1:${PORT}${DEMO ? " (demo loop)" : ""}`));
