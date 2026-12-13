"""One-command launcher: llama-server + jarvis-core + UI, with clean shutdown.

    python -m jarvis_core.launcher [--config config/jarvis.toml] [--ui exe|vite|none]
                                   [--backend cpu|vulkan] [--model X.gguf] [--demo]

Normally invoked through ``scripts/run-jarvis.ps1``. Settings come from the ``[llama_server]``,
``[ui]`` and ``[launcher]`` sections of the shared TOML config (the core reads the rest).

Shutdown: Ctrl+C, closing the UI window, or any component dying stops everything this launcher
started (UI -> core -> llama-server). A llama-server that was already running is reused and left
alone. On Windows the launcher also joins a Job Object with KILL_ON_JOB_CLOSE, so closing the
console window cannot leave an orphaned llama-server holding a gigabyte of RAM.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .lan import load_token
from .config import ConfigError, default_config_path, load_config, read_toml_layers, repo_root, resolve_in

IS_WINDOWS = os.name == "nt"
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000


def say(msg: str) -> None:
    print(f"[launcher {datetime.now():%H:%M:%S}] {msg}", flush=True)


# --------------------------------------------------------------------------- settings

@dataclass
class LlamaSettings:
    enabled: bool = True
    backend: str = "cpu"
    cpu_dir: str = "bin/llama-b13171-cpu"
    vulkan_dir: str = "bin/llama-b13171-vulkan"
    model: str = ""
    host: str = "127.0.0.1"
    port: int = 8080
    ctx_size: int = 4096
    threads: int = 4
    threads_batch: int = 6
    gpu_layers: int = 0
    parallel: int = 1
    cache_ram_mib: int = 256
    extra_args: list[str] = field(default_factory=list)
    startup_timeout_s: float = 120.0

    @property
    def binary(self) -> Path:
        if self.backend not in ("cpu", "vulkan"):
            raise ConfigError(f"[llama_server] backend must be cpu or vulkan, not {self.backend!r}")
        exe = "llama-server.exe" if IS_WINDOWS else "llama-server"
        return Path(self.cpu_dir if self.backend == "cpu" else self.vulkan_dir) / exe

    def command(self) -> list[str]:
        cmd = [
            str(self.binary), "-m", self.model,
            "--host", self.host, "--port", str(self.port),
            "-c", str(self.ctx_size), "-t", str(self.threads), "-tb", str(self.threads_batch),
            "-np", str(self.parallel), "--cache-ram", str(self.cache_ram_mib),
        ]
        if self.backend == "vulkan":
            cmd += ["-ngl", str(self.gpu_layers)]
        return cmd + list(self.extra_args)


@dataclass
class UiSettings:
    mode: str = "auto"
    exe: str = "ui/src-tauri/target/release/jarvis-ui.exe"  # relative to the repo root
    vite_url: str = "http://127.0.0.1:5173/"


@dataclass
class LauncherSettings:
    log_dir: str = "logs"
    profile: str = ""
    stop_when_ui_closes: bool = True


def _section(data: dict[str, Any], name: str, cls):
    values = data.get(name, {})
    known = set(cls.__dataclass_fields__)
    unknown = set(values) - known
    if unknown:
        raise ConfigError(f"unknown setting(s) in [{name}]: {sorted(unknown)}")
    obj = cls()
    for k, v in values.items():
        default = getattr(obj, k)
        if isinstance(default, bool) and not isinstance(v, bool):
            raise ConfigError(f"[{name}] {k}: expected true/false")
        if isinstance(default, (int, float)) and not isinstance(default, bool):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ConfigError(f"[{name}] {k}: expected a number")
            v = type(default)(v)
        if isinstance(default, str) and not isinstance(v, str):
            raise ConfigError(f"[{name}] {k}: expected a string")
        if isinstance(default, list) and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            raise ConfigError(f"[{name}] {k}: expected a list of strings")
        setattr(obj, k, v)
    return obj


# --------------------------------------------------------------------------- helpers

def port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    with contextlib.suppress(OSError), socket.create_connection((host, port), timeout=timeout):
        return True
    return False


_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_status(url: str, timeout: float = 2.0) -> int | None:
    try:
        with _NO_PROXY.open(url, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError):
        return None


def kill_on_close_job() -> object | None:
    """Put this process (and therefore every child it starts) in a Job Object that kills all
    members when the launcher dies. Returns the job handle (keep it alive) or None."""
    if not IS_WINDOWS:
        return None
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class BASIC(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class EXTENDED(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BASIC), ("IoInfo", IO),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    JobObjectExtendedLimitInformation = 9

    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK
    ok = k32.SetInformationJobObject(
        wintypes.HANDLE(job), JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info))
    if not ok or not k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(k32.GetCurrentProcess())):
        say(f"note: could not create kill-on-close job (error {ctypes.get_last_error()}); "
            "if this window is closed abruptly, stop llama-server manually")
        return None
    return job


def open_browser(url: str) -> None:
    """Open the user's browser *outside* our job, so stopping JARVIS never closes the browser."""
    if IS_WINDOWS:
        flags = CREATE_BREAKAWAY_FROM_JOB | CREATE_NO_WINDOW
        try:
            # Quoted: cmd would otherwise split the URL at "&".
            subprocess.Popen(f'cmd /c start "" "{url}"', creationflags=flags, close_fds=True)
            return
        except OSError:
            pass
        say(f"open {url} in your browser")
    else:
        import webbrowser

        webbrowser.open(url)


@dataclass
class Child:
    name: str
    proc: subprocess.Popen
    log: Path | None = None
    critical: bool = True


class Launcher:
    def __init__(self, cfg_path: Path, args: argparse.Namespace):
        data, used, self.profile = read_toml_layers(cfg_path, args.profile)
        self.cfg_path = cfg_path
        self.sources = used
        self.core_cfg = load_config(cfg_path, profile=self.profile)
        self.llama = _section(data, "llama_server", LlamaSettings)
        self.ui = _section(data, "ui", UiSettings)
        self.opts = _section(data, "launcher", LauncherSettings)
        if args.backend:
            self.llama.backend = args.backend
        if args.model:
            self.llama.model = args.model
        if args.ui:
            self.ui.mode = args.ui
        if self.ui.mode not in ("auto", "exe", "vite", "none"):
            raise ConfigError(f"[ui] mode must be auto, exe, vite or none, not {self.ui.mode!r}")
        data = self.core_cfg.data_dir
        self.llama.cpu_dir = resolve_in(data, self.llama.cpu_dir)
        self.llama.vulkan_dir = resolve_in(data, self.llama.vulkan_dir)
        if args.model and Path(args.model).is_file():
            self.llama.model = str(Path(args.model).resolve())
        else:
            self.llama.model = resolve_in(data, self.llama.model)
        self.opts.log_dir = resolve_in(data, self.opts.log_dir)
        self.ui.exe = resolve_in(repo_root(), self.ui.exe)
        self.demo = args.demo
        self.lan = args.lan or self.core_cfg.lan
        self.new_token = args.new_token
        self.tunnel = args.tunnel
        self.public_url = ""
        self.children: list[Child] = []
        self.log_dir = Path(self.opts.log_dir)
        self.stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    # ---------------------------------------------------------------- process management

    def _spawn(self, name: str, cmd: list[str], *, log: bool, cwd: Path | None = None,
               critical: bool = True, env: dict[str, str] | None = None) -> Child:
        log_path = None
        stdout = stderr = None
        if log:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.log_dir / f"{self.stamp}-{name}.log"
            stdout = open(log_path, "wb")  # noqa: SIM115 - closed with the process
            stderr = subprocess.STDOUT
        flags = CREATE_NEW_PROCESS_GROUP if IS_WINDOWS else 0  # our Ctrl+C is handled here, not by children
        proc = subprocess.Popen(cmd, cwd=cwd, stdout=stdout, stderr=stderr, stdin=subprocess.DEVNULL,
                                creationflags=flags, env=env)
        child = Child(name, proc, log_path, critical)
        self.children.append(child)
        say(f"started {name} (pid {proc.pid})" + (f", log: {log_path}" if log_path else ""))
        return child

    def _stop(self, child: Child) -> None:
        if child.proc.poll() is not None:
            return
        say(f"stopping {child.name} (pid {child.proc.pid})")
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/PID", str(child.proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            child.proc.terminate()
        try:
            child.proc.wait(10)
        except subprocess.TimeoutExpired:
            child.proc.kill()

    def stop_all(self) -> None:
        for child in reversed(self.children):
            self._stop(child)

    @staticmethod
    def _tail(path: Path | None, n: int = 15) -> str:
        if not path or not path.is_file():
            return ""
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join("    " + line for line in lines[-n:])

    # ---------------------------------------------------------------- components

    def start_llama(self) -> None:
        s = self.llama
        base = f"http://{s.host}:{s.port}"
        if self.demo or self.core_cfg.llm != "openai":
            say("LLM: mock (no llama-server needed)")
            return
        if port_open(s.host, s.port):
            say(f"LLM: something is already listening on {base}; reusing it (it will not be stopped)")
            self._wait_health(base, None)
            return
        if not s.enabled:
            say(f"LLM: [llama_server] enabled = false and nothing is listening on {base}; "
                "the core will report llm_unavailable until you start one")
            return
        if not s.binary.is_file():
            raise ConfigError(f"llama-server not found: {s.binary} (run scripts/setup.ps1, or check [llama_server] {s.backend}_dir)")
        if not Path(s.model).is_file():
            raise ConfigError(f"model not found: {s.model} (run scripts/setup.ps1, or check [llama_server] model)")
        say(f"LLM: starting llama-server ({s.backend}) with {Path(s.model).name}, "
            f"ctx {s.ctx_size}, {s.threads} threads")
        child = self._spawn("llama-server", s.command(), log=True)
        self._wait_health(base, child)

    def _wait_health(self, base: str, child: Child | None) -> None:
        t0 = time.monotonic()
        deadline = t0 + self.llama.startup_timeout_s
        while time.monotonic() < deadline:
            if child and child.proc.poll() is not None:
                raise RuntimeError(f"llama-server exited with code {child.proc.returncode}:\n{self._tail(child.log)}")
            status = http_status(base + "/health")
            if status == 200:
                say(f"LLM ready in {time.monotonic() - t0:.1f} s")
                return
            time.sleep(0.25)
        raise RuntimeError(f"llama-server not healthy after {self.llama.startup_timeout_s:.0f} s "
                           f"(last log lines):\n{self._tail(child.log if child else None)}")

    def start_tunnel(self) -> None:
        """A Cloudflare quick tunnel to the core's public port. The URL is new on every run."""
        exe = Path(self.core_cfg.data_dir) / "bin" / "cloudflared" / "cloudflared-windows-amd64.exe"
        if not exe.is_file():
            raise ConfigError(f"cloudflared not found: {exe} (run scripts/setup.ps1 -Tunnel)")
        say("starting a Cloudflare quick tunnel")
        child = self._spawn("tunnel", [str(exe), "tunnel", "--no-autoupdate", "--url",
                                       f"http://127.0.0.1:{self.core_cfg.ui_port}"], log=True)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and child.proc.poll() is None:
            found = re.search(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com",
                              child.log.read_text(encoding="utf-8", errors="replace"))
            if found:
                self.public_url = found.group(0)
                return
            time.sleep(0.5)
        raise RuntimeError(f"the tunnel did not start:\n{self._tail(child.log)}")

    def build_web_ui(self) -> None:
        """The core serves ui/dist to the phone; rebuild it so it matches the sources (~seconds)."""
        ui_dir = repo_root() / "ui"
        npm = shutil.which("npm.cmd" if IS_WINDOWS else "npm")
        if npm and (ui_dir / "node_modules").is_dir():
            say("building the web UI for phone access")
            subprocess.run([npm, "run", "build"], cwd=ui_dir, check=True, stdout=subprocess.DEVNULL)
        elif not (ui_dir / "dist" / "index.html").is_file():
            raise ConfigError("the web UI is not built: run scripts/setup.ps1 first")

    def start_core(self) -> None:
        c = self.core_cfg
        if port_open(c.host, c.port):
            raise RuntimeError(f"port {c.port} is already in use: is another jarvis-core running? "
                               "Stop it, or change [core] port.")
        cmd = [sys.executable, "-m", "jarvis_core", "--config", str(self.cfg_path)]
        if self.profile:
            cmd += ["--profile", self.profile]
        if self.demo:
            cmd.append("--demo")
        if self.lan or self.tunnel:
            self.build_web_ui()
            if self.lan:
                cmd.append("--lan")
            if self.tunnel:
                cmd += ["--tunnel", "--public-url", self.public_url]
            if self.new_token:
                cmd.append("--new-token")
        child = self._spawn("core", cmd, log=False)
        deadline = time.monotonic() + 30
        while not port_open(c.host, c.port):
            if child.proc.poll() is not None:
                raise RuntimeError(f"jarvis-core exited with code {child.proc.returncode} (see output above)")
            if time.monotonic() > deadline:
                raise RuntimeError("jarvis-core did not start listening within 30 s")
            time.sleep(0.1)
        say(f"core ready on ws://{c.host}:{c.port}")

    def start_ui(self) -> None:
        core_url = f"ws://{self.core_cfg.host}:{self.core_cfg.port}"
        mode = self.ui.mode
        if self.tunnel and mode != "none":
            mode = "vite"  # in tunnel mode this PC must pair too; only the browser UI can
            say(f"UI: none. Connect any client to {core_url} (e.g. jarvis-client)")
            return
        if mode == "auto":
            mode = "exe" if Path(self.ui.exe).is_file() else "vite"
            if mode == "vite":
                say("UI: desktop app not built; using the browser UI (Vite)")
        if mode == "exe":
            exe = Path(self.ui.exe)
            if not exe.is_file():
                raise ConfigError(f"UI exe not found: {exe}. Build it (see ui/README.md) or use --ui vite")
            self._spawn("ui", [str(exe), f"--core={core_url}", "--no-mock"], log=True,
                        critical=self.opts.stop_when_ui_closes)
            return
        ui_dir = repo_root() / "ui"
        npm = shutil.which("npm.cmd" if IS_WINDOWS else "npm")
        if not npm:
            raise ConfigError("npm not found; install Node.js or use --ui exe")
        if not (ui_dir / "node_modules").is_dir():
            say("UI: installing npm dev dependencies (first run only)")
            subprocess.run([npm, "install", "--no-audit", "--no-fund"], cwd=ui_dir, check=True)
        self._spawn("vite", [npm, "run", "dev"], log=True, cwd=ui_dir)
        host_port = self.ui.vite_url.split("//", 1)[1].split("/", 1)[0]
        host, port = host_port.rsplit(":", 1)
        deadline = time.monotonic() + 60
        while not port_open(host, int(port)):
            if time.monotonic() > deadline:
                raise RuntimeError("Vite dev server did not start within 60 s")
            time.sleep(0.2)
        url = self.ui.vite_url + ("&" if "?" in self.ui.vite_url else "?") + f"mock=0&core={core_url}"
        say(f"UI: {url}")
        if self.tunnel:
            url += "#pair=" + load_token(self.core_cfg.data_dir)
        open_browser(url)

    # ---------------------------------------------------------------- main loop

    def run(self) -> int:
        say(f"config: {', '.join(str(p) for p in self.sources)}"
            + (f"  [profile: {self.profile}]" if self.profile else ""))
        t0 = time.monotonic()
        try:
            self.start_llama()
            if self.tunnel:
                self.start_tunnel()
            self.start_core()
            self.start_ui()
            say(f"JARVIS is up in {time.monotonic() - t0:.1f} s. Press Ctrl+C to stop everything.")
            while True:
                for child in self.children:
                    code = child.proc.poll()
                    if code is not None:
                        if child.name == "ui":
                            say("UI closed; shutting down")
                            return 0
                        if child.critical:
                            say(f"{child.name} exited unexpectedly (code {code}); shutting down")
                            tail = self._tail(child.log)
                            if tail:
                                print(tail, flush=True)
                            return 1
                time.sleep(0.5)
        except KeyboardInterrupt:
            say("Ctrl+C: shutting down")
            return 0
        except (ConfigError, RuntimeError, subprocess.CalledProcessError) as e:
            say(f"ERROR: {e}")
            return 1
        finally:
            self.stop_all()
            say("all stopped")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="run-jarvis", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", type=Path, help="TOML config (default: config/jarvis.toml)")
    p.add_argument("--ui", choices=["auto", "exe", "vite", "none"], help="override [ui] mode")
    p.add_argument("--backend", choices=["cpu", "vulkan"], help="override [llama_server] backend")
    p.add_argument("--model", help="override [llama_server] model (path to .gguf)")
    p.add_argument("--profile", help="apply [profiles.<name>] from the config, e.g. low-memory")
    p.add_argument("--demo", action="store_true", help="mock every engine; no llama-server")
    p.add_argument("--lan", action="store_true", help="allow a paired phone on the home network for this run")
    p.add_argument("--new-token", action="store_true", help="with --lan/--tunnel: new pairing token")
    p.add_argument("--tunnel", action="store_true", help="reach JARVIS from the internet (Cloudflare quick tunnel)")
    a = p.parse_args(argv)
    cfg_path = a.config or default_config_path()
    if cfg_path is None:
        print("no config file: expected config/jarvis.toml", file=sys.stderr)
        return 2
    try:
        launcher = Launcher(cfg_path.resolve(), a)
    except ConfigError as e:
        print(f"bad configuration: {e}", file=sys.stderr)
        return 2
    job = kill_on_close_job()  # noqa: F841 - must stay referenced for the launcher's lifetime
    return launcher.run()


if __name__ == "__main__":
    sys.exit(main())
