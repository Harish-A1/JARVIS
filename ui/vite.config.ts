import { defineConfig } from "vite";

// Tauri expects a fixed dev port; see src-tauri/tauri.conf.json (build.devUrl).
export default defineConfig({
  clearScreen: false,
  server: {
    port: 5173,
    strictPort: true,
    host: "127.0.0.1",
    watch: { ignored: ["**/src-tauri/**"] },
  },
  build: {
    target: "es2022",
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
    // WebView2 is evergreen Chromium; no legacy polyfills needed.
    modulePreload: { polyfill: false },
  },
});
