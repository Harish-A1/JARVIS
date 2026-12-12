"""llama-bench sweep: pp512 / tg128 tok/s, CPU vs Vulkan, 6 vs 12 threads, peak RAM.

Usage (from repo root, bench venv):
    python bench/llm/run_llama_bench.py Qwen3.5-0.8B-Q4_K_M.gguf Qwen3.5-2B-Q4_K_M.gguf

Each config runs ``llama-bench -r 2`` (median of 2 repetitions after a warmup),
gated by ``wait_for_quiet`` so background load is recorded with every result.
Raw rows are appended to docs/benchmarks/results/llm_bench.jsonl.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.hw import DATA_ROOT, append_jsonl, median, run_quiet_cmd, wait_for_quiet  # noqa: E402

BIN = DATA_ROOT / "bin"
LLAMA_CPU = BIN / "llama-b13171-cpu" / "llama-bench.exe"
LLAMA_VK = BIN / "llama-b13171-vulkan" / "llama-bench.exe"
MODELS = DATA_ROOT / "models" / "llm"

CONFIGS = {
    "cpu-t6": (LLAMA_CPU, ["-t", "6", "-ngl", "0"]),
    "cpu-t12": (LLAMA_CPU, ["-t", "12", "-ngl", "0"]),
    "vulkan-t6": (LLAMA_VK, ["-t", "6", "-ngl", "99"]),
    "vulkan-t12": (LLAMA_VK, ["-t", "12", "-ngl", "99"]),
}


def run(model: str, cfg: str, reps: int) -> dict:
    exe, extra = CONFIGS[cfg]
    cond = wait_for_quiet(label=f"{model} {cfg}")
    cmd = [str(exe), "-m", str(MODELS / model), "-p", "512", "-n", "128", "-r", str(reps),
           "-o", "json", *extra]
    proc, peak_mb, sys_drop_mb = run_quiet_cmd(cmd, timeout=1800)
    row = {"model": model, "config": cfg, "conditions": cond, "peak_rss_mb": peak_mb,
           "sys_avail_drop_mb": sys_drop_mb, "rc": proc.returncode}
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        row["error"] = (proc.stderr or "")[-2000:]
        return row
    for t in data:
        kind = "pp512" if t["n_prompt"] and not t["n_gen"] else "tg128"
        row[kind] = median(t.get("samples_ts") or [t["avg_ts"]])
        row[kind + "_samples"] = t.get("samples_ts")
    row["n_threads"] = data[0].get("n_threads")
    row["backend"] = data[0].get("backends")
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--configs", default=",".join(CONFIGS))
    ap.add_argument("--reps", type=int, default=2)
    a = ap.parse_args()
    for m in a.models:
        for cfg in a.configs.split(","):
            row = run(m, cfg, a.reps)
            append_jsonl("llm_bench", row)
            print(f"{m:40s} {cfg:11s} pp512={row.get('pp512')} tg128={row.get('tg128')} "
                  f"rss={row['peak_rss_mb']}MB sysdrop={row['sys_avail_drop_mb']}MB "
                  f"noisy={row['conditions']['noisy']} {row.get('error','')[:200]}", flush=True)


if __name__ == "__main__":
    main()
