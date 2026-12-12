// JARVIS orb UI host. Deliberately tiny: the window, the embedded frontend and
// one command that hands launch flags to the UI. All protocol traffic goes
// straight from the WebView to jarvis-core over ws://127.0.0.1:8765.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::Serialize;

#[derive(Serialize)]
struct LaunchFlags {
    /// Some(true) = start in demo/mock mode, Some(false) = force real core, None = UI decides.
    mock: Option<bool>,
    /// Override for the core WebSocket URL.
    core_url: Option<String>,
    /// Pin an orb state in mock mode (screenshots / measurements).
    state: Option<String>,
    /// Show the perf overlay on start.
    stats: bool,
    /// Paint an opaque background instead of a transparent window.
    opaque: bool,
}

/// Flags: `--mock`, `--no-mock`, `--core=ws://host:port`, `--state=<orb state>`, `--stats`, `--opaque`
/// Env:   JARVIS_UI_MOCK=1|0, JARVIS_CORE_URL=ws://host:port, JARVIS_UI_STATE=<orb state>
#[tauri::command]
fn launch_flags() -> LaunchFlags {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut mock = std::env::var("JARVIS_UI_MOCK")
        .ok()
        .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"));
    if args.iter().any(|a| a == "--mock") {
        mock = Some(true);
    }
    if args.iter().any(|a| a == "--no-mock") {
        mock = Some(false);
    }
    let core_url = args
        .iter()
        .find_map(|a| a.strip_prefix("--core=").map(str::to_owned))
        .or_else(|| std::env::var("JARVIS_CORE_URL").ok())
        .filter(|u| u.starts_with("ws://") || u.starts_with("wss://"));
    let state = args
        .iter()
        .find_map(|a| a.strip_prefix("--state=").map(str::to_owned))
        .or_else(|| std::env::var("JARVIS_UI_STATE").ok());
    let stats = args.iter().any(|a| a == "--stats");
    let opaque = args.iter().any(|a| a == "--opaque");
    LaunchFlags { mock, core_url, state, stats, opaque }
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![launch_flags])
        .run(tauri::generate_context!())
        .expect("error while running JARVIS UI");
}
