"""Shared measurement-hygiene helpers for the Phase 0 benchmarks.

Every measured run should:
  1. call ``wait_for_quiet()`` first; it records Available RAM and background CPU%
     and waits/retries while the machine is too busy (thresholds below);
  2. store the returned ``conditions`` dict next to the result, so noisy runs can be
     flagged in the report.

"Free RAM" here means Windows *Available* memory (free + zeroed + standby cache),
which is what the OS can hand to a new process without paging anything out.
"""
from __future__ import annotations

import json
import os
import platform
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import psutil

MIN_AVAIL_GB = float(os.environ.get("BENCH_MIN_AVAIL_GB", "3.5"))
MAX_BG_CPU = float(os.environ.get("BENCH_MAX_BG_CPU", "25"))

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = REPO_ROOT / "docs" / "benchmarks" / "results"
DATA_ROOT = Path(os.environ.get("JARVIS_DATA_DIR") or REPO_ROOT / "data")


def snapshot(cpu_interval: float = 3.0) -> dict:
    vm = psutil.virtual_memory()
    sw = psutil.swap_memory()
    return {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "avail_gb": round(vm.available / 2**30, 2),
        "used_pct": vm.percent,
        "swap_used_gb": round(sw.used / 2**30, 2),
        "bg_cpu_pct": round(psutil.cpu_percent(interval=cpu_interval), 1),
    }


def wait_for_quiet(min_avail_gb: float = MIN_AVAIL_GB, max_cpu: float = MAX_BG_CPU,
                   max_wait_s: float | None = None, poll_s: float = 15, label: str = "") -> dict:
    """Block until the machine is quiet enough, or until ``max_wait_s`` passes.

    Returns the conditions dict with ``noisy`` set when thresholds were not met
    (the run still happens so the benchmark can make progress, but is flagged).
    """
    if max_wait_s is None:
        max_wait_s = float(os.environ.get("BENCH_MAX_WAIT_S", "900"))
    t0 = time.time()
    tries = 0
    while True:
        tries += 1
        c = snapshot()
        ok = c["avail_gb"] >= min_avail_gb and c["bg_cpu_pct"] <= max_cpu
        if ok or time.time() - t0 > max_wait_s:
            c["noisy"] = not ok
            c["waited_s"] = round(time.time() - t0)
            c["tries"] = tries
            print(f"[conditions{(' ' + label) if label else ''}] avail={c['avail_gb']}GB "
                  f"bgcpu={c['bg_cpu_pct']}% noisy={c['noisy']} waited={c['waited_s']}s",
                  file=sys.stderr, flush=True)
            return c
        print(f"[conditions] busy (avail={c['avail_gb']}GB cpu={c['bg_cpu_pct']}%), waiting...",
              file=sys.stderr, flush=True)
        time.sleep(poll_s)


class PeakMem:
    """Track peak working set of a process (and its children) in a background thread.

    On Windows psutil exposes ``peak_wset`` per process, which is exact for a single
    process; we also poll ``rss`` across the tree to catch helper processes.
    """

    def __init__(self, pid: int | None = None, interval: float = 0.05):
        self.pid = pid or os.getpid()
        self.interval = interval
        self.peak_rss = 0
        self.avail_start = psutil.virtual_memory().available
        self.min_avail = self.avail_start
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _tree_rss(self) -> int:
        try:
            p = psutil.Process(self.pid)
            procs = [p] + p.children(recursive=True)
        except psutil.Error:
            return 0
        total = 0
        for q in procs:
            try:
                total += q.memory_info().rss
            except psutil.Error:
                pass
        return total

    def _run(self):
        while not self._stop.is_set():
            self.peak_rss = max(self.peak_rss, self._tree_rss())
            self.min_avail = min(self.min_avail, psutil.virtual_memory().available)
            time.sleep(self.interval)

    def peak_wset(self) -> int:
        try:
            mi = psutil.Process(self.pid).memory_info()
            return getattr(mi, "peak_wset", 0)
        except psutil.Error:
            return 0

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *exc):
        self.peak_rss = max(self.peak_rss, self._tree_rss())
        self._stop.set()
        self._t.join(timeout=1)

    @property
    def sys_drop_mb(self) -> float:
        """Largest drop in system Available RAM during the run (captures iGPU/UMA buffers)."""
        return round((self.avail_start - self.min_avail) / 2**20, 1)

    @property
    def peak_mb(self) -> float:
        return round(max(self.peak_rss, self.peak_wset()) / 2**20, 1)


def median(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 3) if xs else None


def hw_info() -> dict:
    vm = psutil.virtual_memory()
    return {
        "platform": platform.platform(),
        "cpu": platform.processor(),
        "logical_cpus": psutil.cpu_count(),
        "physical_cpus": psutil.cpu_count(logical=False),
        "ram_total_gb": round(vm.total / 2**30, 1),
        "python": sys.version.split()[0],
    }


def save_result(name: str, payload: dict) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"hw": hw_info(), **payload}
    path = RESULTS_DIR / f"{name}.json"
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"saved {path}", file=sys.stderr)
    return path


def append_jsonl(name: str, row: dict) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    with open(RESULTS_DIR / f"{name}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def run_quiet_cmd(cmd: list[str], timeout: float | None = None, **kw):
    """Run a command, tracking memory. Returns (proc, peak_rss_mb, sys_avail_drop_mb)."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", **kw)
    with PeakMem(p.pid) as pm:
        out, err = p.communicate(timeout=timeout)
    return (subprocess.CompletedProcess(cmd, p.returncode, out, err),
            round(pm.peak_rss / 2**20, 1), pm.sys_drop_mb)


if __name__ == "__main__":
    print(json.dumps({"hw": hw_info(), "now": snapshot()}, indent=2))
