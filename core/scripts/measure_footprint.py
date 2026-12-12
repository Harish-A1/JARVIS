"""Measure jarvis-core's RAM and CPU footprint (idle and during demo turns).

    python scripts/measure_footprint.py --idle 60 --turns 3 -- --demo
    python scripts/measure_footprint.py --idle 60 --turns 0 -- --llm openai   (no server running)

Everything after ``--`` is passed to ``python -m jarvis_core``. Requires the dev extra (psutil).
On Windows a venv's python.exe is a small launcher that spawns the real interpreter as a
child; both are reported and summed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import time

import psutil
from websockets.asyncio.client import connect


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def tree(proc: psutil.Process) -> list[psutil.Process]:
    return [proc, *proc.children(recursive=True)]


def mem(procs) -> dict[str, float]:
    out = {"rss_mb": 0.0, "private_mb": 0.0, "uss_mb": 0.0}
    for p in procs:
        try:
            fi = p.memory_full_info()
        except psutil.Error:
            continue
        out["rss_mb"] += fi.rss / 2**20  # Windows: working set
        out["private_mb"] += getattr(fi, "private", fi.rss) / 2**20  # Windows: private bytes (commit)
        out["uss_mb"] += fi.uss / 2**20
    return {k: round(v, 1) for k, v in out.items()}


def cpu_seconds(procs) -> float:
    total = 0.0
    for p in procs:
        try:
            t = p.cpu_times()
            total += t.user + t.system
        except psutil.Error:
            pass
    return total


def phase(procs, seconds: float, label: str, samples: int = 10) -> dict:
    c0, t0 = cpu_seconds(procs), time.perf_counter()
    mems = []
    for _ in range(samples):
        time.sleep(seconds / samples)
        mems.append(mem(procs))
    wall = time.perf_counter() - t0
    cpu = cpu_seconds(procs) - c0
    return {
        "phase": label,
        "seconds": round(wall, 1),
        "cpu_pct_one_core": round(100 * cpu / wall, 3),
        "cpu_pct_machine": round(100 * cpu / wall / psutil.cpu_count(), 3),
        "mem_end": mems[-1],
        "rss_mb_max": max(m["rss_mb"] for m in mems),
    }


async def run_turns(url: str, n: int) -> float:
    t0 = time.perf_counter()
    async with connect(url, proxy=None) as ws:
        await ws.send(json.dumps({"type": "hello", "id": "m-0", "ts": 0,
                                  "payload": {"client": "measure", "protocol_version": "1.0"}}))
        for i in range(n):
            await ws.send(json.dumps({"type": "user.text", "id": f"m-{i+1}", "ts": 0,
                                      "payload": {"text": f"Turn {i}: give me a status report"}}))
            busy = False
            async for raw in ws:
                m = json.loads(raw)
                if m["type"] == "state.changed":
                    if m["payload"]["state"] != "idle":
                        busy = True
                    elif busy:
                        break
    return time.perf_counter() - t0


async def idle_connected(url: str, seconds: float, procs) -> dict:
    async with connect(url, proxy=None) as ws:
        await ws.send(json.dumps({"type": "hello", "id": "m-0", "ts": 0,
                                  "payload": {"client": "measure", "protocol_version": "1.0"}}))
        return await asyncio.to_thread(phase, procs, seconds, "idle, 1 client connected")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--idle", type=float, default=60.0, help="seconds per idle phase")
    ap.add_argument("--turns", type=int, default=3, help="demo text turns for the active phase")
    ap.add_argument("core_args", nargs="*")
    a = ap.parse_args()

    port = free_port()
    cmd = [sys.executable, "-m", "jarvis_core", "--port", str(port), *a.core_args]
    t_start = time.perf_counter()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                if proc.poll() is not None:
                    raise SystemExit(f"core exited with {proc.returncode}")
                time.sleep(0.05)
        ready = time.perf_counter() - t_start
        time.sleep(1.0)
        procs = tree(psutil.Process(proc.pid))
        url = f"ws://127.0.0.1:{port}"

        results = {
            "args": a.core_args,
            "python": sys.version.split()[0],
            "processes": [{"pid": p.pid, "exe": os.path.basename(p.exe())} for p in procs],
            "startup_to_listening_s": round(ready, 2),
            "per_process_after_start": {f"{p.pid}:{os.path.basename(p.exe())}": mem([p]) for p in procs},
            "phases": [phase(procs, a.idle, "idle, no client")],
        }
        results["phases"].append(asyncio.run(idle_connected(url, a.idle / 2, procs)))
        if a.turns:
            c0 = cpu_seconds(procs)
            wall = asyncio.run(run_turns(url, a.turns))
            cpu = cpu_seconds(procs) - c0
            results["phases"].append({
                "phase": f"active: {a.turns} demo turns (realistic pacing)",
                "seconds": round(wall, 1),
                "cpu_pct_one_core": round(100 * cpu / wall, 2),
                "cpu_pct_machine": round(100 * cpu / wall / psutil.cpu_count(), 3),
                "mem_end": mem(procs),
            })
        print(json.dumps(results, indent=2))
    finally:
        # Stop only the processes this script started (launcher + its interpreter child).
        try:
            started = tree(psutil.Process(proc.pid))
        except psutil.Error:
            started = []
        for p in reversed(started):
            try:
                p.terminate()
            except psutil.Error:
                pass
        psutil.wait_procs(started, timeout=10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
