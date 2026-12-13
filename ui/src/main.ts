// JARVIS orb UI: app controller.
//
// URL parameters (handy in a plain browser via `npm run dev`):
//   ?mock=1|0        force demo mode on/off (otherwise the DEMO toggle, persisted)
//   ?core=ws://...   core URL (default ws://127.0.0.1:8765)
//   ?state=thinking  pin a state in demo mode (implies mock=1, no demo loop)
//   ?stats=1         show the perf overlay (F3 toggles)
//   ?dpr=1.5         devicePixelRatio cap      ?scale=0.75  extra render scale
//   ?idlefps=10      idle frame rate (0 = render only on change)
//   ?panel=0         start with the transcript collapsed
// In Tauri the host reads `--mock`, `--no-mock`, `--core=ws://..`, `--state=<s>`, `--stats`, `--opaque`
// and JARVIS_UI_MOCK / JARVIS_CORE_URL / JARVIS_UI_STATE (see src-tauri/src/main.rs).

import { Microphone, Speaker } from "./audio/phone-audio";
import { OrbRenderer } from "./orb/orb";
import { ORB_STATES, type CoreEvent, type CoreLink, type LinkStatus, type OrbState, type UiCommand } from "./protocol/types";
import { MockLink } from "./transport/mock-link";
import { WsLink } from "./transport/ws-link";
import { closeWindow, isTauri, launchFlags, minimize, watchMinimized } from "./ui/host";
import { forgetPairing, isLanPage, isNativeApp, lanCoreUrl, pairingToken, storePairing, takePairingFromUrl } from "./ui/pairing";
import { Transcript } from "./ui/transcript";

const DEFAULT_CORE_URL = "ws://127.0.0.1:8765";
const LS_MOCK = "jarvis.ui.mock";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const params = new URLSearchParams(location.search);
const numParam = (k: string) => (params.has(k) ? Number(params.get(k)) : undefined);

const app = $("app");
const canvas = $<HTMLCanvasElement>("orb");
const stateLabel = $("state-label");
const linkEl = $("link");
const linkText = $("link-text");
const btnDemo = $<HTMLButtonElement>("btn-demo");
const btnPtt = $<HTMLButtonElement>("btn-ptt");
const btnSend = $<HTMLButtonElement>("btn-send");
const input = $<HTMLInputElement>("text");
const statsEl = $("stats");

if (isTauri()) document.documentElement.classList.add("host");
if (params.get("panel") === "0") app.classList.remove("panel-open");

const orb = new OrbRenderer(canvas, {
  maxDpr: numParam("dpr"),
  renderScale: numParam("scale"),
  idleFps: numParam("idlefps"),
});
const transcript = new Transcript($("log"), $("partial"));

let link: CoreLink | null = null;
let mock: MockLink | null = null;
const native = isNativeApp(); // the Android app: text and voice
const lan = native || (!isTauri() && isLanPage()); // or served to a phone browser: text only
// The app, or the page over an https tunnel (a secure context, so the browser allows the microphone).
const audio = native || (lan && location.protocol === "https:");
const textOnly = lan && !audio;
const mic = new Microphone();
const speaker = new Speaker();
const pairScreen = $("pair");
takePairingFromUrl(); // also on the PC: in tunnel mode the launcher's link carries the code
if (lan) {
  app.classList.add("lan");
  if (native) app.classList.add("native");
}
let coreUrl = lan ? lanCoreUrl() : (params.get("core") ?? DEFAULT_CORE_URL);
let lastStatus: LinkStatus | null = null;
let pttDown = false;

/**
 * Protocol v1.0 audio.level is LINEAR RMS (full scale 1.0; speech ~0.02-0.3).
 * Map to a perceptual 0..1 for the orb: -48 dBFS -> 0, -8 dBFS -> 1.
 * 0.02 (-34 dB) -> ~0.35, 0.1 (-20 dB) -> 0.7, 0.3 (-10.5 dB) -> ~0.94.
 */
function levelCurve(rms: number): number {
  if (rms <= 0) return 0;
  const db = 20 * Math.log10(rms);
  return Math.min(1, Math.max(0, (db + 48) / 40));
}

// ---- state -> view ------------------------------------------------------------

function setState(state: OrbState) {
  orb.setState(state);
  app.dataset.state = state;
  stateLabel.textContent = state.toUpperCase();
  if (state !== "listening" && pttDown) setPtt(false, false);
}

function handleEvent(ev: CoreEvent) {
  switch (ev.kind) {
    case "hello":
      transcript.add(
        "system",
        `${ev.server || "core"} · protocol ${ev.protocolVersion}${ev.capabilities.length ? " · " + ev.capabilities.join(", ") : ""}`,
      );
      break;
    case "state":
      setState(ev.state);
      break;
    case "level":
      orb.setLevel(ev.source, levelCurve(ev.rms));
      break;
    case "transcriptPartial":
      transcript.partial(ev.text);
      break;
    case "transcriptFinal":
      transcript.final(ev.text);
      break;
    case "assistantDelta":
      transcript.assistantDelta(ev.text);
      break;
    case "audioStart":
      speaker.begin(ev.rate);
      break;
    case "audioEnd":
      if (ev.cancelled) speaker.flush();
      break;
    case "assistantDone":
      if (ev.finishReason === "cancelled") transcript.interrupt();
      else transcript.assistantDone(ev.text);
      break;
    case "error":
      transcript.interrupt();
      transcript.add("error", `${ev.code}: ${ev.message}${ev.fatal ? " (fatal)" : ""}`);
      break;
  }
}

function handleStatus(status: LinkStatus, detail?: string) {
  linkEl.dataset.status = status;
  linkText.textContent = status === "mock" ? "demo" : status;
  linkEl.title = detail ? `${status} — ${detail}` : status;
  const usable = status === "connected" || status === "mock";
  btnPtt.disabled = !usable || textOnly; // browser microphones need HTTPS
  btnSend.disabled = !usable;
  if (status !== lastStatus) {
    if (status === "connected") transcript.add("system", `connected to ${coreUrl}`);
    if (status === "disconnected" && lastStatus === "connected") {
      transcript.interrupt();
      transcript.add("system", "core disconnected — reconnecting…");
      setState("idle");
    }
    if (status === "connecting" && lastStatus === null) transcript.add("system", `waiting for core at ${coreUrl}…`);
    lastStatus = status;
  }
}

// ---- link management ---------------------------------------------------------------

function useLink(useMock: boolean, pinned?: OrbState) {
  link?.stop();
  lastStatus = null;
  transcript.interrupt();
  setState("idle");
  if (useMock) {
    mock = new MockLink({ auto: !pinned });
    link = mock;
  } else {
    mock = null;
    const ws = new WsLink(coreUrl, pairingToken() ?? undefined, audio);
    if (audio) ws.onBinary((pcm) => speaker.push(pcm));
    ws.onUnauthorized(() => {
      forgetPairing();
      showPairing("That code was not accepted. Paste the current pairing link from the PC.");
    });
    link = ws;
  }
  link.onEvent(handleEvent);
  link.onStatus(handleStatus);
  link.start();
  if (pinned && mock) mock.setManualState(pinned);
  btnDemo.classList.toggle("on", useMock);
}

function send(cmd: UiCommand) {
  link?.send(cmd);
}

// ---- phone pairing ----------------------------------------------------------------

function showPairing(message?: string) {
  if (message) $("pair-message").textContent = message;
  pairScreen.hidden = false;
}

$("pair-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (!storePairing($<HTMLInputElement>("pair-code").value, $<HTMLInputElement>("pair-host").value)) {
    showPairing(native ? "Paste the whole pairing link, or fill in both the PC address and the code." : "Enter the code.");
    return;
  }
  $<HTMLInputElement>("pair-code").value = "";
  pairScreen.hidden = true;
  coreUrl = lanCoreUrl();
  useLink(false);
});
if (lan) window.addEventListener("hashchange", () => location.reload()); // a new link opened in this tab
if (native) {
  $("pair-host").hidden = false;
  linkEl.addEventListener("click", () => showPairing("Enter a new pairing link, or the PC address and code."));
  $("btn-pair-close").addEventListener("click", () => (pairScreen.hidden = true));
}

// ---- input: text, PTT, shortcuts -------------------------------------------------

function submitText() {
  const text = input.value.trim();
  if (!text || btnSend.disabled) return;
  input.value = "";
  if (audio) speaker.unlock();
  transcript.add("user", text);
  send({ kind: "userText", text });
}

function setPtt(down: boolean, notify = true) {
  if (down === pttDown) return;
  if (down && btnPtt.disabled) return;
  pttDown = down;
  btnPtt.classList.toggle("active", down);
  if (audio) {
    if (down) {
      speaker.flush();
      speaker.unlock();
    } else mic.stop();
  }
  if (notify) send({ kind: down ? "pttStart" : "pttStop" });
  if (audio && down) void record();
}

async function record() {
  const ws = link as WsLink;
  try {
    await mic.start((pcm) => ws.sendBinary(pcm));
  } catch (e) {
    setPtt(false, false);
    send({ kind: "cancel" });
    transcript.add("error", `Microphone: ${e instanceof Error ? e.message : e}. Allow it for JARVIS in Android settings.`);
  }
}

btnSend.addEventListener("click", submitText);
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter") submitText();
  if (e.key === "Escape") {
    e.stopPropagation(); // first Esc just leaves the input; a second one cancels
    input.blur();
  }
});

btnPtt.addEventListener("pointerdown", (e) => {
  btnPtt.setPointerCapture(e.pointerId);
  setPtt(true);
});
btnPtt.addEventListener("pointerup", () => setPtt(false));
btnPtt.addEventListener("pointercancel", () => setPtt(false));

const typing = () => document.activeElement === input;

window.addEventListener("keydown", (e) => {
  if (e.key === "F3") {
    e.preventDefault();
    statsEl.hidden = !statsEl.hidden;
    return;
  }
  if (e.ctrlKey && e.key.toLowerCase() === "b") {
    e.preventDefault();
    app.classList.toggle("panel-open");
    return;
  }
  if (typing()) return;
  if (e.code === "Space") {
    e.preventDefault();
    if (!e.repeat) setPtt(true);
  } else if (e.key === "Escape") {
    setPtt(false, false);
    transcript.interrupt();
    send({ kind: "cancel" });
  } else if (mock && /^[1-5]$/.test(e.key)) {
    mock.setManualState(ORB_STATES[Number(e.key) - 1]);
  } else if (mock && e.key === "0") {
    mock.setAuto(true);
  } else if (e.key.length === 1 && !e.ctrlKey && !e.altKey && !e.metaKey && /\S/.test(e.key)) {
    input.focus(); // start typing anywhere
  }
});
window.addEventListener("keyup", (e) => {
  if (e.code === "Space" && pttDown) setPtt(false);
});
window.addEventListener("blur", () => setPtt(false));

$("btn-panel").addEventListener("click", () => app.classList.toggle("panel-open"));
btnDemo.addEventListener("click", () => {
  const next = !mock;
  localStorage.setItem(LS_MOCK, next ? "1" : "0");
  useLink(next);
});
$("btn-min").addEventListener("click", minimize);
$("btn-close").addEventListener("click", closeWindow);
watchMinimized((m) => orb.setHidden(m));

// ---- perf overlay ----------------------------------------------------------------

function updateStats() {
  if (!statsEl.hidden) {
    const s = orb.getStats();
    const mem = (performance as Performance & { memory?: { usedJSHeapSize: number } }).memory;
    statsEl.textContent =
      `state   ${orb.getState()}\n` +
      `fps     ${s.fps.toFixed(1)} / ${s.targetFps}${s.paused ? " (paused)" : ""}\n` +
      `js/frm  ${s.cpuMs.toFixed(2)} ms\n` +
      `canvas  ${s.width}x${s.height} @${s.dpr.toFixed(2)}\n` +
      `gl      ${s.gl}\n` +
      (mem ? `heap    ${(mem.usedJSHeapSize / 1048576).toFixed(1)} MB\n` : "") +
      `link    ${lastStatus ?? "-"}`;
  }
  window.setTimeout(updateStats, 500);
}
if (params.get("stats") === "1") statsEl.hidden = false;
updateStats();

// ---- boot ------------------------------------------------------------------------

(async () => {
  const flags = await launchFlags();
  if (flags.core_url) coreUrl = flags.core_url;
  const pinnedParam = params.get("state") ?? flags.state;
  if (flags.stats) statsEl.hidden = false;
  if (flags.opaque) document.documentElement.classList.add("opaque");
  const pinned = pinnedParam && (ORB_STATES as readonly string[]).includes(pinnedParam) ? (pinnedParam as OrbState) : undefined;
  let useMock: boolean;
  if (pinned) useMock = true;
  else if (params.has("mock")) useMock = params.get("mock") === "1";
  else if (flags.mock !== null) useMock = flags.mock;
  else useMock = localStorage.getItem(LS_MOCK) === "1";
  orb.start();
  if (lan) {
    if (textOnly) {
      btnPtt.title = "Voice needs the JARVIS app";
      transcript.add("system", "Phone mode: type your messages. Voice needs the JARVIS app.");
    } else transcript.add("system", "Hold the microphone button to talk. Tap the status at the top to change PC.");
    if (!pairingToken()) {
      showPairing();
      return;
    }
    useMock = false;
  }
  useLink(useMock, pinned);
})();
