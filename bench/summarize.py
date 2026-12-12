"""Print markdown tables from docs/benchmarks/results/* (used to build docs/benchmarks/README.md).

    python bench/summarize.py
For llama-bench rows the most recent *non-noisy* row per (model, config) wins (falls back
to the latest noisy row, marked with *). For llama-server rows the latest row per
(model, backend) that has reasoning explicitly off wins; older rows (thinking disabled
only via chat_template_kwargs, no --reasoning off) are marked "(a)".
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common.hw import RESULTS_DIR  # noqa: E402


def jsonl(name):
    p = RESULTS_DIR / f"{name}.jsonl"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def llm_bench():
    best = {}
    for r in jsonl("llm_bench"):
        k = (r["model"], r["config"])
        if k not in best or not r["conditions"]["noisy"] or best[k]["conditions"]["noisy"]:
            best[k] = r
    print("| Model | Config | pp512 tok/s | tg128 tok/s | Peak RSS MB | Avail RAM before (GB) | BG CPU % |")
    print("|---|---|---|---|---|---|---|")
    for (m, c), r in best.items():
        star = "*" if r["conditions"]["noisy"] else ""
        print(f"| {m.replace('.gguf', '')} | {c}{star} | {r.get('pp512')} | {r.get('tg128')} | {r['peak_rss_mb']} | "
              f"{r['conditions']['avail_gb']} | {r['conditions']['bg_cpu_pct']} |")


def llm_server():
    best = {}
    for r in jsonl("llm_server"):
        k = (r["model"], r["backend"])
        if "reasoning" in r or k not in best or "reasoning" not in best[k]:
            best[k] = r
    print("| Model | Backend | Sys prompt tok | Cold TTFT s | Cold 1st sentence s | Turn-2 TTFT s (cached tok) | "
          "Turn-2 1st sentence s | Short-prompt TTFT s | Gen tok/s | Tool calls valid/correct % (schema) | "
          "Unconstrained valid % | Peak RSS MB |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for (m, b), r in best.items():
        c, w, s = r["cold"], r["warm_turn2"], r.get("short_no_system", {})
        tc, tu = r.get("tools_constrained", {}), r.get("tools_unconstrained", {})
        dag = "" if "reasoning" in r else " (a)"
        print(f"| {m.replace('.gguf', '')}{dag} | {b} t{r['threads']} | {r['system_prompt_tokens']} | {c['ttft_s']} | "
              f"{c['first_sentence_s']} | {w['ttft_s']} ({w['cache_n']:.0f}) | {w['first_sentence_s']} | "
              f"{s.get('ttft_s')} | {w['gen_tps']:.1f} | {tc.get('valid_pct')}/{tc.get('correct_pct')} | "
              f"{tu.get('valid_pct')} | {r['peak_rss_mb']} |")


def single(name, cols):
    p = RESULTS_DIR / f"{name}.json"
    if not p.exists():
        return
    rows = json.loads(p.read_text(encoding="utf-8"))["results"]
    print("| " + " | ".join(cols) + " | noisy |")
    print("|" + "---|" * (len(cols) + 1))
    for r in rows:
        print("| " + " | ".join(str(r.get(c)) for c in cols) + f" | {r['conditions']['noisy']} |")


def tts_rows(cols):
    rows = jsonl("tts")
    print("| " + " | ".join(cols) + " | noisy |")
    print("|" + "---|" * (len(cols) + 1))
    for r in rows:
        print("| " + " | ".join(str(r.get(c)) for c in cols) + f" | {r['conditions']['noisy']} |")


if __name__ == "__main__":
    print("### llama-bench\n"); llm_bench()
    print("\n### llama-server voice turn\n"); llm_server()
    print("\n### STT\n"); single("stt", ["model", "threads", "wer_pct", "rtf_overall", "vad_rtf",
                                        "latency_3to5s_median_s", "load_s", "peak_rss_mb"])
    print("\n### TTS\n"); tts_rows( ["engine", "threads", "ttfa_s", "sentence_rtf", "reply_rtf", "load_s",
                                        "peak_rss_mb", "model_mb"])
