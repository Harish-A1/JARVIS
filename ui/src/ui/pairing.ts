// Phone access over the home network: the page served by jarvis-core's LAN web server (text only)
// and the Android app (text and voice). The desktop app and the Vite dev server use neither.

const LS_TOKEN = "jarvis.ui.token";
const LS_WS_PORT = "jarvis.ui.wsPort";
const LS_HOST = "jarvis.ui.host";
const LS_URL = "jarvis.ui.url"; // full wss:// address of an internet (tunnel) link

/** Running inside the Android app. */
export const isNativeApp = (): boolean =>
  !!(window as Window & { Capacitor?: { isNativePlatform?: () => boolean } }).Capacitor?.isNativePlatform?.();

export function isLanPage(): boolean {
  const host = location.hostname;
  return (
    !import.meta.env.DEV &&
    (location.protocol === "http:" || location.protocol === "https:") &&
    !["localhost", "127.0.0.1", "[::1]"].includes(host) &&
    !host.endsWith(".localhost")
  );
}

/** Accepts a full pairing link, or a code (plus, in the app, the PC address). Stores it;
 *  returns false if something needed is missing. */
export function storePairing(text: string, address = ""): boolean {
  const s = text.trim();
  if (!s) return false;
  const fragment = s.includes("#") ? s.slice(s.indexOf("#") + 1) : s;
  const params = new URLSearchParams(fragment.includes("=") ? fragment : `pair=${fragment}`);
  const token = params.get("pair");
  const secure = /^https:\/\/([^/#?]+)/.exec(s)?.[1];
  const linked = secure ?? /^http:\/\/([^/:#]+)/.exec(s)?.[1];
  const host = linked ?? address.trim().replace(/^\w+:\/\//, "").replace(/[/:].*$/, "");
  if (!token || (isNativeApp() && !host && !localStorage.getItem(LS_HOST))) return false;
  if (secure) localStorage.setItem(LS_URL, `wss://${secure}/ws`);
  else if (host) localStorage.removeItem(LS_URL);
  if (host) localStorage.setItem(LS_HOST, host);
  localStorage.setItem(LS_TOKEN, token);
  const port = params.get("ws");
  if (port) localStorage.setItem(LS_WS_PORT, port);
  return true;
}

/** Take the token out of the address bar (#pair=...) as soon as the page loads. */
export function takePairingFromUrl(): void {
  if (!location.hash.includes("pair=")) return;
  storePairing(location.hash);
  history.replaceState(null, "", location.pathname + location.search);
}

export const pairingToken = (): string | null => localStorage.getItem(LS_TOKEN);
export const forgetPairing = (): void => localStorage.removeItem(LS_TOKEN);
export const lanCoreUrl = (): string => {
  if (isNativeApp()) {
    const url = localStorage.getItem(LS_URL);
    if (url) return url;
  } else if (location.protocol === "https:") return `wss://${location.host}/ws`;
  const host = isNativeApp() ? localStorage.getItem(LS_HOST) || "localhost" : location.hostname;
  return `ws://${host}:${localStorage.getItem(LS_WS_PORT) || "8765"}`;
};
