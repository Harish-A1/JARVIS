// Microphone capture and speech playback for the phone app. Audio travels as raw PCM16 mono:
// 16 kHz from the microphone to the core, and at the rate announced by audio.start back.

const MIC_RATE = 16000;

export class Microphone {
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private node: ScriptProcessorNode | null = null;
  private wanted = false;
  /** Samples sent during the last recording (shown in diagnostics). */
  sent = 0;

  /** Resolves once recording (or immediately if stop() was called meanwhile). Throws if the
   *  microphone is unavailable or the permission was refused. */
  async start(onFrame: (pcm: ArrayBuffer) => void): Promise<void> {
    this.wanted = true;
    this.sent = 0;
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("no microphone access on this device");
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (!this.wanted) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    this.stream = stream;
    this.ctx = new AudioContext();
    void this.ctx.resume();
    const ratio = this.ctx.sampleRate / MIC_RATE;
    this.node = this.ctx.createScriptProcessor(2048, 1, 1);
    this.node.onaudioprocess = (e) => {
      const input = e.inputBuffer.getChannelData(0);
      const out = new Int16Array(Math.floor(input.length / ratio));
      for (let i = 0; i < out.length; i++) {
        // average the source samples behind each output sample (simple low-pass)
        const from = Math.floor(i * ratio);
        const to = Math.min(input.length, Math.max(from + 1, Math.floor((i + 1) * ratio)));
        let sum = 0;
        for (let j = from; j < to; j++) sum += input[j];
        out[i] = Math.max(-1, Math.min(1, sum / (to - from))) * 32767;
      }
      this.sent += out.length;
      onFrame(out.buffer);
    };
    this.ctx.createMediaStreamSource(stream).connect(this.node);
    this.node.connect(this.ctx.destination); // required for onaudioprocess to run; outputs silence
  }

  stop() {
    this.wanted = false;
    if (this.node) this.node.onaudioprocess = null;
    this.node?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    void this.ctx?.close();
    this.node = null;
    this.stream = null;
    this.ctx = null;
  }
}

export class Speaker {
  private ctx: AudioContext | null = null;
  private sources = new Set<AudioBufferSourceNode>();
  private next = 0;
  private rate = 24000;
  /** Samples received since the page loaded (shown in diagnostics). */
  received = 0;

  /** Call from a tap, so the browser allows sound. */
  unlock() {
    this.ctx ??= new AudioContext();
    void this.ctx.resume();
  }

  begin(rate: number) {
    this.rate = rate;
    this.unlock();
  }

  push(pcm: ArrayBuffer) {
    if (!this.ctx) return;
    const samples = new Int16Array(pcm);
    if (!samples.length) return;
    this.received += samples.length;
    const buffer = this.ctx.createBuffer(1, samples.length, this.rate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) data[i] = samples[i] / 32768;
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.ctx.destination);
    this.next = Math.max(this.next, this.ctx.currentTime + 0.05);
    source.start(this.next);
    this.next += buffer.duration;
    this.sources.add(source);
    source.onended = () => this.sources.delete(source);
  }

  /** Drop everything queued (cancel, or the user starts talking). */
  flush() {
    for (const s of this.sources) s.stop();
    this.sources.clear();
    this.next = 0;
  }
}
