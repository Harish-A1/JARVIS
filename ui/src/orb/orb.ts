// WebGL orb renderer + frame governor.
//
// Performance policy (the LLM shares the iGPU and memory bandwidth):
//  - active states (listening/thinking/speaking/error) and transitions: 30 fps
//  - idle once the transition has settled: 10 fps
//  - document hidden / window minimised: fully paused (no timers, no rAF)
//  - backing store = CSS size * min(devicePixelRatio, maxDpr) * renderScale
//  - single full-screen triangle, one draw call, no textures, no depth buffer

import type { AudioSource, OrbState } from "../protocol/types";
import { FRAG, VERT } from "./shaders";

type Vec3 = [number, number, number];

interface Params {
  colA: Vec3;
  colB: Vec3;
  energy: number;
  flow: number; // plasma flow speed
  grid: number; // grid rotation speed
  spin: number; // ring comet/spin speed
  ripple: number;
  bars: number;
  arcs: number;
  glitch: number;
  breath: number;
}

const PRESETS: Record<OrbState, Params> = {
  idle: {
    colA: [0.12, 0.62, 1.0], colB: [0.35, 0.3, 1.0],
    energy: 0.45, flow: 0.12, grid: 0.08, spin: 0.25,
    ripple: 0, bars: 0, arcs: 0, glitch: 0, breath: 1,
  },
  listening: {
    colA: [0.1, 0.95, 0.85], colB: [0.1, 0.55, 1.0],
    energy: 0.85, flow: 0.35, grid: 0.18, spin: 0.6,
    ripple: 1, bars: 0, arcs: 0, glitch: 0, breath: 0.3,
  },
  thinking: {
    colA: [1.0, 0.62, 0.16], colB: [0.2, 0.7, 1.0],
    energy: 0.85, flow: 1.1, grid: 0.7, spin: 2.6,
    ripple: 0, bars: 0, arcs: 1, glitch: 0, breath: 0,
  },
  speaking: {
    colA: [0.3, 0.82, 1.0], colB: [0.85, 0.95, 1.0],
    energy: 1.0, flow: 0.5, grid: 0.22, spin: 0.9,
    ripple: 0, bars: 1, arcs: 0, glitch: 0, breath: 0.2,
  },
  error: {
    colA: [1.0, 0.16, 0.14], colB: [1.0, 0.5, 0.2],
    energy: 0.7, flow: 0.08, grid: 0.03, spin: 0.08,
    ripple: 0, bars: 0, arcs: 0, glitch: 1, breath: 0.5,
  },
};

const SCALARS = ["energy", "flow", "grid", "spin", "ripple", "bars", "arcs", "glitch", "breath"] as const;

const clone = (p: Params): Params => ({ ...p, colA: [...p.colA], colB: [...p.colB] });

export interface OrbOptions {
  maxDpr?: number; // cap for devicePixelRatio (default 1.5)
  renderScale?: number; // extra multiplier, e.g. 0.75 for weaker GPUs (default 1)
  activeFps?: number; // default 30
  idleFps?: number; // default 10; 0 = render only on change
  transitionTau?: number; // seconds, default 0.28
}

export interface OrbStats {
  fps: number; // frames actually rendered in the last second
  targetFps: number;
  cpuMs: number; // avg JS time per frame (uniform upload + draw submit)
  width: number;
  height: number;
  dpr: number;
  paused: boolean;
  gl: string;
}

// Ring base orientations (tiltX, tiltZ) in radians.
const RING_TILTS: [number, number][] = [
  [1.15, 0.35],
  [1.35, -0.6],
  [0.95, 1.2],
];
const RING_SPEEDS = [0.9, -0.65, 0.45];

export class OrbRenderer {
  private gl: WebGLRenderingContext | WebGL2RenderingContext | null = null;
  private prog: WebGLProgram | null = null;
  private u: Record<string, WebGLUniformLocation | null> = {};
  private glKind = "none";

  private cur: Params = clone(PRESETS.idle);
  private target: Params = clone(PRESETS.idle);
  private state: OrbState = "idle";

  private mic = 0;
  private tts = 0;
  private micTarget = 0;
  private ttsTarget = 0;
  private micAt = 0;
  private ttsAt = 0;

  private flowPhase = 0;
  private gridPhase = 0;
  private ringPhase = [0, 0, 0];
  private ringHead = [0, 2.1, 4.2];
  private precess = 0;

  private t0 = performance.now();
  private last = 0;
  private nextDue = 0;
  private timer: number | undefined;
  private raf: number | undefined;
  private hiddenDoc = false;
  private hiddenExt = false;
  private running = false;
  private settled = false;

  private frames = 0;
  private cpuAcc = 0;
  private statWindowStart = performance.now();
  private stats: OrbStats;

  private readonly opts: Required<OrbOptions>;
  private ro: ResizeObserver;

  constructor(private readonly canvas: HTMLCanvasElement, opts: OrbOptions = {}) {
    this.opts = {
      maxDpr: opts.maxDpr ?? 1.5,
      renderScale: opts.renderScale ?? 1,
      activeFps: opts.activeFps ?? 30,
      idleFps: opts.idleFps ?? 10,
      transitionTau: opts.transitionTau ?? 0.28,
    };
    this.stats = { fps: 0, targetFps: 0, cpuMs: 0, width: 0, height: 0, dpr: 1, paused: false, gl: "none" };

    canvas.addEventListener("webglcontextlost", (e) => {
      e.preventDefault();
      this.gl = null;
      this.cancelFrame();
    });
    canvas.addEventListener("webglcontextrestored", () => {
      this.initGl();
      this.kick();
    });
    document.addEventListener("visibilitychange", () => {
      this.hiddenDoc = document.visibilityState === "hidden";
      this.kick();
    });
    this.hiddenDoc = document.visibilityState === "hidden";

    this.ro = new ResizeObserver(() => {
      this.resize();
      this.kick(true);
    });
    this.ro.observe(canvas);

    this.initGl();
    this.resize();
  }

  // ---- public API ---------------------------------------------------------

  start() {
    this.running = true;
    this.kick(true);
  }

  stop() {
    this.running = false;
    this.cancelFrame();
  }

  setState(state: OrbState) {
    if (state === this.state) return;
    this.state = state;
    this.target = clone(PRESETS[state]);
    this.settled = false;
    this.kick(true);
  }

  getState(): OrbState {
    return this.state;
  }

  setLevel(source: AudioSource, rms: number) {
    const now = performance.now();
    if (source === "mic") {
      this.micTarget = rms;
      this.micAt = now;
    } else {
      this.ttsTarget = rms;
      this.ttsAt = now;
    }
  }

  /** External visibility signal (e.g. Tauri window minimised). */
  setHidden(hidden: boolean) {
    this.hiddenExt = hidden;
    this.kick(true);
  }

  getStats(): OrbStats {
    return { ...this.stats, paused: this.isPaused(), targetFps: this.targetFps() };
  }

  // ---- GL setup -------------------------------------------------------------

  private initGl() {
    const attrs: WebGLContextAttributes = {
      alpha: true,
      premultipliedAlpha: true,
      antialias: false,
      depth: false,
      stencil: false,
      preserveDrawingBuffer: false,
      powerPreference: "low-power",
    };
    let gl: WebGLRenderingContext | WebGL2RenderingContext | null = this.canvas.getContext("webgl2", attrs);
    this.glKind = "webgl2";
    if (!gl) {
      gl = this.canvas.getContext("webgl", attrs);
      this.glKind = gl ? "webgl1" : "none";
    }
    this.gl = gl;
    this.stats.gl = this.glKind;
    if (!gl) {
      console.error("[orb] WebGL unavailable");
      return;
    }
    const compile = (type: number, src: string) => {
      const s = gl!.createShader(type)!;
      gl!.shaderSource(s, src);
      gl!.compileShader(s);
      if (!gl!.getShaderParameter(s, gl!.COMPILE_STATUS)) throw new Error(`[orb] shader: ${gl!.getShaderInfoLog(s)}`);
      return s;
    };
    const prog = gl.createProgram()!;
    gl.attachShader(prog, compile(gl.VERTEX_SHADER, VERT));
    gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FRAG));
    gl.bindAttribLocation(prog, 0, "aPos");
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(`[orb] link: ${gl.getProgramInfoLog(prog)}`);
    gl.useProgram(prog);
    this.prog = prog;

    // One oversized triangle covering the viewport.
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
    gl.disable(gl.DEPTH_TEST);
    gl.disable(gl.BLEND);

    const names = [
      "uRes", "uTime", "uColA", "uColB", "uEnergy", "uFlowPhase", "uGridPhase", "uMic", "uTts",
      "uRipple", "uBars", "uArcs", "uGlitch", "uBreath", "uRing0", "uRing1", "uRing2", "uRingHead",
    ];
    this.u = {};
    for (const n of names) this.u[n] = gl.getUniformLocation(prog, n);
  }

  private resize() {
    const rect = this.canvas.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, this.opts.maxDpr) * this.opts.renderScale;
    const w = Math.max(1, Math.round(rect.width * dpr));
    const h = Math.max(1, Math.round(rect.height * dpr));
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
    this.stats.width = w;
    this.stats.height = h;
    this.stats.dpr = dpr;
  }

  // ---- frame governor ---------------------------------------------------------

  private isPaused() {
    return !this.running || this.hiddenDoc || this.hiddenExt || !this.gl;
  }

  private targetFps() {
    if (this.isPaused()) return 0;
    const calm = this.state === "idle" && this.settled;
    return calm ? this.opts.idleFps : this.opts.activeFps;
  }

  private cancelFrame() {
    window.clearTimeout(this.timer);
    if (this.raf !== undefined) cancelAnimationFrame(this.raf);
    this.timer = undefined;
    this.raf = undefined;
  }

  /** (Re)schedule the loop after a state/visibility change. */
  private kick(immediate = false) {
    if (this.isPaused()) {
      this.cancelFrame();
      return;
    }
    if (immediate || (this.timer === undefined && this.raf === undefined)) {
      this.cancelFrame();
      this.nextDue = 0;
      this.raf = requestAnimationFrame(this.tick);
    }
  }

  private schedule() {
    const fps = this.targetFps();
    if (fps <= 0) return; // paused, or idleFps = 0 and settled
    const interval = 1000 / fps;
    this.nextDue = Math.max(this.nextDue + interval, performance.now() + interval * 0.5);
    // Sleep with a timer (no 60 Hz rAF wake-ups), then align to vsync with one rAF.
    const delay = Math.max(0, this.nextDue - performance.now() - 8);
    this.timer = window.setTimeout(() => {
      this.timer = undefined;
      this.raf = requestAnimationFrame(this.tick);
    }, delay);
  }

  private tick = (nowRaf: number) => {
    this.raf = undefined;
    if (this.isPaused()) return;
    const t0 = performance.now();
    const now = nowRaf || t0;
    if (this.nextDue === 0) this.nextDue = now;
    const dt = this.last ? Math.min((now - this.last) / 1000, 0.25) : 1 / 30;
    this.last = now;

    this.update(dt, now);
    this.draw((now - this.t0) / 1000);

    // stats
    this.frames++;
    this.cpuAcc += performance.now() - t0;
    if (now - this.statWindowStart >= 1000) {
      const secs = (now - this.statWindowStart) / 1000;
      this.stats.fps = this.frames / secs;
      this.stats.cpuMs = this.frames ? this.cpuAcc / this.frames : 0;
      this.frames = 0;
      this.cpuAcc = 0;
      this.statWindowStart = now;
    }
    this.schedule();
  };

  // ---- animation state --------------------------------------------------------

  private update(dt: number, now: number) {
    const k = 1 - Math.exp(-dt / this.opts.transitionTau);
    let maxDiff = 0;
    for (const key of SCALARS) {
      const d = this.target[key] - this.cur[key];
      this.cur[key] += d * k;
      maxDiff = Math.max(maxDiff, Math.abs(d));
    }
    for (let i = 0; i < 3; i++) {
      const da = this.target.colA[i] - this.cur.colA[i];
      const db = this.target.colB[i] - this.cur.colB[i];
      this.cur.colA[i] += da * k;
      this.cur.colB[i] += db * k;
      maxDiff = Math.max(maxDiff, Math.abs(da), Math.abs(db));
    }

    // Audio levels: stale after 300 ms -> fall to zero. Fast attack, slower release.
    if (now - this.micAt > 300) this.micTarget = 0;
    if (now - this.ttsAt > 300) this.ttsTarget = 0;
    const env = (cur: number, tgt: number) => {
      const tau = tgt > cur ? 0.045 : 0.22;
      return cur + (tgt - cur) * (1 - Math.exp(-dt / tau));
    };
    this.mic = env(this.mic, this.micTarget);
    this.tts = env(this.tts, this.ttsTarget);

    this.settled = maxDiff < 0.004 && this.mic < 0.01 && this.tts < 0.01;

    // Integrate phases so speed changes never cause jumps.
    const c = this.cur;
    this.flowPhase += dt * c.flow;
    this.gridPhase += dt * c.grid;
    this.precess += dt * (0.05 + 0.25 * c.arcs);
    for (let i = 0; i < 3; i++) {
      this.ringPhase[i] += dt * RING_SPEEDS[i] * (0.3 + c.spin * 0.5);
      this.ringHead[i] += dt * (1.2 + i * 0.35) * c.spin * (i === 1 ? -1 : 1);
    }
  }

  private ringMatrix(i: number): Float32Array {
    // local->world W = Rx(tx) * Rz(tz) * Ry(spin); we upload world->local = W^T.
    // uniformMatrix3fv expects column-major, and column-major(W^T) == row-major(W).
    const [tx0, tz0] = RING_TILTS[i];
    const tx = tx0 + Math.sin(this.precess + i * 2.1) * 0.12;
    const tz = tz0 + this.precess * (i === 2 ? -0.4 : 0.3);
    const s = this.ringPhase[i];
    const cx = Math.cos(tx), sx = Math.sin(tx);
    const cz = Math.cos(tz), sz = Math.sin(tz);
    const cy = Math.cos(s), sy = Math.sin(s);
    // Rz * Ry
    const a = [
      [cz * cy, -sz, cz * sy],
      [sz * cy, cz, sz * sy],
      [-sy, 0, cy],
    ];
    // Rx * a
    const W = [
      a[0],
      [cx * a[1][0] - sx * a[2][0], cx * a[1][1] - sx * a[2][1], cx * a[1][2] - sx * a[2][2]],
      [sx * a[1][0] + cx * a[2][0], sx * a[1][1] + cx * a[2][1], sx * a[1][2] + cx * a[2][2]],
    ];
    return new Float32Array([...W[0], ...W[1], ...W[2]]);
  }

  private draw(time: number) {
    const gl = this.gl;
    if (!gl || !this.prog) return;
    const u = this.u;
    const c = this.cur;
    gl.viewport(0, 0, this.canvas.width, this.canvas.height);
    gl.uniform2f(u.uRes, this.canvas.width, this.canvas.height);
    gl.uniform1f(u.uTime, time % 3600);
    gl.uniform3fv(u.uColA, c.colA);
    gl.uniform3fv(u.uColB, c.colB);
    gl.uniform1f(u.uEnergy, c.energy);
    gl.uniform1f(u.uFlowPhase, this.flowPhase % 1000);
    gl.uniform1f(u.uGridPhase, this.gridPhase % (Math.PI * 2));
    gl.uniform1f(u.uMic, this.mic);
    gl.uniform1f(u.uTts, this.tts);
    gl.uniform1f(u.uRipple, c.ripple);
    gl.uniform1f(u.uBars, c.bars);
    gl.uniform1f(u.uArcs, c.arcs);
    gl.uniform1f(u.uGlitch, c.glitch);
    gl.uniform1f(u.uBreath, c.breath);
    gl.uniformMatrix3fv(u.uRing0, false, this.ringMatrix(0));
    gl.uniformMatrix3fv(u.uRing1, false, this.ringMatrix(1));
    gl.uniformMatrix3fv(u.uRing2, false, this.ringMatrix(2));
    gl.uniform3f(u.uRingHead, this.ringHead[0] % (Math.PI * 2), this.ringHead[1] % (Math.PI * 2), this.ringHead[2] % (Math.PI * 2));
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
}
