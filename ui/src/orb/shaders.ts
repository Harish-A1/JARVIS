// GLSL ES 1.00 so it runs on both WebGL2 and WebGL1 contexts.
// Everything is analytic (no textures, no multi-pass) to stay cheap on a
// Vega 7 iGPU that shares memory bandwidth with the LLM.

export const VERT = /* glsl */ `
attribute vec2 aPos;
void main() { gl_Position = vec4(aPos, 0.0, 1.0); }
`;

export const FRAG = /* glsl */ `
precision highp float;

uniform vec2  uRes;
uniform float uTime;
uniform vec3  uColA;      // primary hue
uniform vec3  uColB;      // accent hue
uniform float uEnergy;    // overall brightness / activity
uniform float uFlowPhase; // integrated plasma flow (CPU-side, no jumps on speed change)
uniform float uGridPhase; // integrated grid rotation
uniform float uMic;       // smoothed mic level 0..1
uniform float uTts;       // smoothed tts level 0..1
uniform float uRipple;    // listening amount
uniform float uBars;      // speaking amount
uniform float uArcs;      // thinking amount
uniform float uGlitch;    // error amount
uniform float uBreath;    // idle breathing amount
uniform mat3  uRing0;     // ring orientations (world -> ring local)
uniform mat3  uRing1;
uniform mat3  uRing2;
uniform vec3  uRingHead;  // comet head angle per ring (radians)

const float PI  = 3.14159265;
const float TAU = 6.28318531;

float hash11(float p) { p = fract(p * 0.1031); p *= p + 33.33; p *= p + p; return fract(p); }
float hash13(vec3 p3) { p3 = fract(p3 * 0.1031); p3 += dot(p3, p3.zyx + 31.32); return fract((p3.x + p3.y) * p3.z); }

float vnoise(vec3 x) {
  vec3 i = floor(x); vec3 f = fract(x);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(mix(hash13(i + vec3(0,0,0)), hash13(i + vec3(1,0,0)), f.x),
                 mix(hash13(i + vec3(0,1,0)), hash13(i + vec3(1,1,0)), f.x), f.y),
             mix(mix(hash13(i + vec3(0,0,1)), hash13(i + vec3(1,0,1)), f.x),
                 mix(hash13(i + vec3(0,1,1)), hash13(i + vec3(1,1,1)), f.x), f.y), f.z);
}

float fbm(vec3 p) {
  float a = 0.5, s = 0.0;
  for (int i = 0; i < 3; i++) { s += a * vnoise(p); p = p * 2.03 + 7.1; a *= 0.5; }
  return s;
}

// 1 on integer lines of x, falling off over w.
float gridLine(float x, float w) {
  float d = abs(fract(x + 0.5) - 0.5);
  return 1.0 - smoothstep(0.0, w, d);
}

// One orbital ring. Returns light; writes depth-ish z into zOut.
vec3 ring(vec2 p, mat3 M, float radius, float head, float idx, float sphereR, float inside) {
  // Orthographic ray (p.x, p.y, z) with direction +z, into ring-local space.
  vec3 o = M * vec3(p, 0.0);
  vec3 d = M * vec3(0.0, 0.0, 1.0);
  float dy = abs(d.y) < 1e-3 ? 1e-3 : d.y;
  float t = -o.y / dy;              // world z of the intersection
  vec3 X = o + t * d;
  float r = length(X.xz);
  float dist = abs(r - radius);
  float ang = atan(X.z, X.x);

  float w = 0.0045 + 0.004 * uEnergy;
  float core = exp(-dist * dist / (w * w));
  float glow = exp(-dist / (0.03 + 0.02 * uEnergy)) * 0.18;

  // Comet travelling around the ring with a trailing tail.
  float rel = fract((head - ang) / TAU);           // 0 at head, grows along the tail
  float lead = exp(-(1.0 - rel) * 90.0);           // short soft ramp ahead of the head
  float comet = max(exp(-rel * (14.0 - 6.0 * uArcs)), lead) * (0.9 + 1.6 * uArcs);

  // Thinking: dashed arc segments chasing each other.
  float segs = 3.0 + idx * 2.0;
  float dash = smoothstep(0.0, 0.04, fract(ang / TAU * segs + head * 0.35) - 0.45) ;
  float arcMask = mix(1.0, 0.35 + 1.4 * dash, uArcs);

  // Error: rings break up into flickering fragments.
  float broken = step(0.35, hash11(floor(ang * 6.0) + floor(uTime * 9.0) * 3.7 + idx * 11.0));
  arcMask *= mix(1.0, broken, uGlitch);

  float base = 0.32 + 0.25 * uEnergy;
  float light = (core * (base * arcMask + comet) + glow * (0.6 + comet)) ;

  // Occlusion: dim the half of the ring behind the sphere.
  float behind = step(0.0, t) * inside; // +z points into the screen
  light *= mix(1.0, 0.18, behind);

  vec3 c = mix(uColA, uColB, 0.35 + 0.35 * sin(ang * 2.0 + idx));
  return c * light;
}

void main() {
  float m = min(uRes.x, uRes.y);
  vec2 p = (gl_FragCoord.xy - 0.5 * uRes) / m * 2.0;  // short axis spans [-1, 1]

  // ---- error glitch: horizontal band displacement + chroma split ----------
  float bandId = floor(p.y * 18.0) + floor(uTime * 14.0) * 17.0;
  float bandOn = step(0.78, hash11(bandId));
  p.x += (hash11(bandId + 5.0) - 0.5) * 0.12 * uGlitch * bandOn;

  float d = length(p);
  float ang = atan(p.y, p.x);

  // ---- silhouette: breathing + audio-driven rim wobble --------------------
  float breath = 0.012 * sin(uTime * 1.4) * uBreath;
  float lvl = max(uMic * uRipple, uTts * uBars);
  float wob = (vnoise(vec3(cos(ang) * 2.2, sin(ang) * 2.2, uTime * 1.6)) - 0.5) * 0.09 * lvl;
  float R = 0.42 * (1.0 + breath + 0.05 * lvl) + wob;

  vec3 col = vec3(0.0);
  float body = 0.0;
  float inside = step(d, R);

  // ---- sphere -------------------------------------------------------------
  if (d < R + 0.02) {
    float dd = min(d, R);
    float z = sqrt(max(R * R - dd * dd, 0.0));
    vec3 n = vec3(p, z) / R;
    float fres = pow(1.0 - clamp(n.z, 0.0, 1.0), 2.2);

    // rotate normal for surface patterns
    float cg = cos(uGridPhase), sg = sin(uGridPhase);
    vec3 q = vec3(cg * n.x + sg * n.z, n.y, -sg * n.x + cg * n.z);
    float tilt = 0.35; float ct = cos(tilt), st = sin(tilt);
    q = vec3(q.x, ct * q.y - st * q.z, st * q.y + ct * q.z);

    float lon = atan(q.x, q.z) / TAU;
    float lat = asin(clamp(q.y, -1.0, 1.0)) / PI;
    float grid = max(gridLine(lon * 24.0, 0.05), gridLine(lat * 12.0, 0.06));
    grid *= 0.15 + 0.85 * fres;

    // Plasma: domain-warped fbm flowing over the surface
    vec3 sp = q * 2.2 + vec3(0.0, uFlowPhase, uFlowPhase * 0.6);
    float warp = fbm(sp + fbm(sp * 1.3 - uFlowPhase * 0.3) * 1.6);
    float plasma = smoothstep(0.35, 0.85, warp);

    // Thinking: a bright latitude scan band sweeping up and down
    float scanY = sin(uTime * 2.4) * 0.8;
    float scan = exp(-pow((q.y - scanY) * 9.0, 2.0)) * uArcs;

    // Inner core glow, pumped by speech
    float coreR = 0.12 + 0.10 * uTts * uBars + 0.05 * uMic * uRipple;
    float coreGlow = exp(-dd * dd / (coreR * coreR)) * (0.35 + 0.9 * uTts * uBars);

    vec3 surf = vec3(0.0);
    surf += uColA * grid * (0.35 + 0.5 * uEnergy);
    surf += mix(uColA, uColB, warp) * plasma * (0.18 + 0.32 * uEnergy) * (0.4 + 0.6 * fres);
    surf += uColA * fres * (0.55 + 0.6 * uEnergy);
    surf += uColB * scan * 0.6;
    surf += mix(uColB, vec3(1.0), 0.5) * coreGlow;

    float edge = 1.0 - smoothstep(R - 0.006, R + 0.006, d);
    col += surf * edge;
    body = edge;
  }

  // ---- crisp rim line + outer halo ---------------------------------------
  float rimD = d - R;
  col += uColA * exp(-rimD * rimD / 0.00004) * (0.5 + 0.6 * uEnergy);
  float halo = exp(-max(rimD, 0.0) * (7.0 - 2.5 * lvl)) * step(0.0, rimD);
  col += mix(uColA, uColB, 0.3) * halo * (0.12 + 0.28 * uEnergy + 0.25 * lvl);

  // ---- listening: ripples propagating outward, amplitude from mic ---------
  if (uRipple > 0.001 && rimD > 0.0) {
    float wv = fract(rimD * 7.0 - uTime * 1.1);
    float rip = smoothstep(0.0, 0.08, wv) * (1.0 - smoothstep(0.08, 0.32, wv));
    float fade = exp(-rimD * 3.5);
    col += uColA * rip * fade * uRipple * (0.18 + 0.9 * uMic);
  }

  // ---- speaking: radial equaliser bars around the sphere ------------------
  if (uBars > 0.001 && rimD > 0.0) {
    float nb = 96.0;
    float a01 = abs(ang) / PI;                       // mirror left/right
    float bi = floor(a01 * nb * 0.5);
    float bf = fract(a01 * nb * 0.5);
    float hN = vnoise(vec3(bi * 0.37, uTime * 7.0, 0.0));
    float h = 0.015 + uTts * (0.07 + 0.22 * hN * hN) ;
    float r0 = 0.035;
    float inBar = step(r0, rimD) * (1.0 - smoothstep(r0 + h - 0.006, r0 + h, rimD));
    float gap = smoothstep(0.12, 0.22, bf) * (1.0 - smoothstep(0.78, 0.88, bf));
    float tip = exp(-abs(rimD - (r0 + h)) * 70.0);
    col += mix(uColA, uColB, (rimD - r0) / max(h, 0.01)) * (inBar * gap * 0.75 + tip * gap * 0.5) * uBars;
  }

  // ---- orbital rings --------------------------------------------------------
  col += ring(p, uRing0, 0.58, uRingHead.x, 0.0, R, inside);
  col += ring(p, uRing1, 0.67, uRingHead.y, 1.0, R, inside);
  col += ring(p, uRing2, 0.76, uRingHead.z, 2.0, R, inside) * 0.8;

  // ---- holo scanlines + error chroma/flicker -------------------------------
  float scanl = 0.92 + 0.08 * sin(gl_FragCoord.y * 1.6 + uTime * 6.0);
  col *= scanl;
  col *= 1.0 - uGlitch * 0.45 * step(0.85, hash11(floor(uTime * 20.0)));
  col.r += uGlitch * bandOn * 0.15 * (col.g + col.b);

  // fade everything out before the (square) canvas edge so nothing is clipped
  col *= 1.0 - smoothstep(0.80, 0.99, d);

  // soft tone-map; alpha = luminance so the window can be transparent
  col = 1.0 - exp(-col * 1.35);
  float a = clamp(max(max(col.r, col.g), col.b) * 1.1, 0.0, 1.0);
  a = max(a, body * 0.72);           // dark glass body behind the sphere
  gl_FragColor = vec4(col, a);       // premultiplied (col is light over black)
}
`;
