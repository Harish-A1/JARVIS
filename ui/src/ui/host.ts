// Thin bridge to the Tauri host. Uses the injected `window.__TAURI__` global
// (app.withGlobalTauri = true) so we don't need the @tauri-apps/api package.
// In a plain browser (vite dev without Tauri) every call is a safe no-op.

interface TauriWindow {
  minimize(): Promise<void>;
  close(): Promise<void>;
  isMinimized(): Promise<boolean>;
  onResized(cb: () => void): Promise<() => void>;
}
interface TauriGlobal {
  core: { invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> };
  window: { getCurrentWindow(): TauriWindow };
}

declare global {
  interface Window {
    __TAURI__?: TauriGlobal;
  }
}

export interface LaunchFlags {
  mock: boolean | null; // null = not specified
  core_url: string | null;
  state: string | null;
  stats: boolean;
  opaque: boolean;
}

export const isTauri = () => typeof window.__TAURI__ !== "undefined";

export async function launchFlags(): Promise<LaunchFlags> {
  if (!isTauri()) return { mock: null, core_url: null, state: null, stats: false, opaque: false };
  try {
    return await window.__TAURI__!.core.invoke<LaunchFlags>("launch_flags");
  } catch (e) {
    console.warn("[host] launch_flags failed", e);
    return { mock: null, core_url: null, state: null, stats: false, opaque: false };
  }
}

export function minimize() {
  void window.__TAURI__?.window.getCurrentWindow().minimize();
}

export function closeWindow() {
  void window.__TAURI__?.window.getCurrentWindow().close();
}

/** Calls cb(true) when the window is minimised, cb(false) when restored. */
export function watchMinimized(cb: (minimized: boolean) => void) {
  if (!isTauri()) return;
  const w = window.__TAURI__!.window.getCurrentWindow();
  void w.onResized(async () => cb(await w.isMinimized()));
}
