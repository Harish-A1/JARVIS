"""llama-server voice-turn latency + JSON-schema-constrained tool-call check.

Usage (repo root, bench venv):
    python bench/llm/server_turn.py Qwen3.5-2B-Q4_K_M.gguf --backend cpu --threads 6
    python bench/llm/server_turn.py Qwen3.5-2B-Q4_K_M.gguf --backend vulkan --threads 6

Measures, through the OpenAI-compatible streaming endpoint (/v1/chat/completions):
  * cold TTFT  - ~600-token system prompt + short question, cache_prompt=false
  * warm TTFT  - 2nd conversational turn (system + q1 + a1 + q2), cache_prompt=true;
                 the server's ``timings.prompt_n`` shows how many tokens were really
                 re-processed, i.e. whether prefix-cache reuse worked
  * time-to-first-sentence (first . ! ? in the streamed content) and gen tok/s
  * tool calls - 10 prompts, response_format=json_schema (grammar-constrained),
                 % valid and % correct
Results: docs/benchmarks/results/llm_server.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import psutil
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.hw import DATA_ROOT, PeakMem, append_jsonl, median, wait_for_quiet  # noqa: E402

BIN = DATA_ROOT / "bin"
SERVERS = {"cpu": BIN / "llama-b13171-cpu" / "llama-server.exe",
           "vulkan": BIN / "llama-b13171-vulkan" / "llama-server.exe"}
MODELS = DATA_ROOT / "models" / "llm"
PORT = 8091
URL = f"http://127.0.0.1:{PORT}"
HERE = Path(__file__).resolve().parent

SYSTEM_PROMPT = (HERE / "system_prompt.txt").read_text(encoding="utf-8")
Q1 = "Hey Jarvis, what's a good way to stay focused when I'm working from home?"
Q2 = "Thanks. And how long should each work block be?"
NO_THINK = {"enable_thinking": False}

SENT_END = re.compile(r"[.!?](\s|$)")


def start_server(model: str, backend: str, threads: int, ctx: int, log: Path) -> subprocess.Popen:
    cmd = [str(SERVERS[backend]), "-m", str(MODELS / model), "--port", str(PORT),
           "-c", str(ctx), "-t", str(threads), "-np", "1", "--jinja", "--reasoning", "off",
           "-ngl", "99" if backend == "vulkan" else "0", "--no-webui"]
    f = open(log, "w", encoding="utf-8")
    p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT)
    p._cmd = cmd  # type: ignore[attr-defined]
    t0 = time.time()
    while time.time() - t0 < 300:
        try:
            if requests.get(URL + "/health", timeout=2).status_code == 200:
                p._load_s = round(time.time() - t0, 2)  # type: ignore[attr-defined]
                return p
        except requests.RequestException:
            pass
        if p.poll() is not None:
            raise RuntimeError(f"server exited, see {log}")
        time.sleep(0.5)
    p.kill()
    raise RuntimeError("server did not become healthy")


def count_tokens(text: str) -> int:
    r = requests.post(URL + "/tokenize", json={"content": text}, timeout=30)
    return len(r.json()["tokens"])


def stream_chat(messages, cache_prompt: bool, max_tokens: int = 160) -> dict:
    body = {"messages": messages, "stream": True, "max_tokens": max_tokens,
            "temperature": 0.7, "top_p": 0.8, "cache_prompt": cache_prompt,
            "chat_template_kwargs": NO_THINK, "timings_per_token": False}
    t0 = time.perf_counter()
    ttft = tfs = None
    text = ""
    reasoning = ""
    timings = {}
    with requests.post(URL + "/v1/chat/completions", json=body, stream=True, timeout=600) as r:
        for line in r.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data: "):
                continue
            data = line[6:]
            if data == "[DONE]":
                break
            ev = json.loads(data)
            if "timings" in ev:
                timings = ev["timings"]
            for ch in ev.get("choices", []):
                reasoning += (ch.get("delta") or {}).get("reasoning_content") or ""
                piece = (ch.get("delta") or {}).get("content") or ""
                if piece:
                    if ttft is None:
                        ttft = time.perf_counter() - t0
                    text += piece
                    if tfs is None and SENT_END.search(text):
                        tfs = time.perf_counter() - t0
    total = time.perf_counter() - t0
    return {"ttft_s": round(ttft, 3) if ttft else None,
            "first_sentence_s": round(tfs, 3) if tfs else None,
            "total_s": round(total, 3), "text": text, "reasoning_chars": len(reasoning),
            "prompt_n": timings.get("prompt_n"), "prompt_tps": timings.get("prompt_per_second"),
            "gen_n": timings.get("predicted_n"), "gen_tps": timings.get("predicted_per_second"),
            "cache_n": timings.get("cache_n")}


# ---------------------------------------------------------------- tool calls
TOOL_SYSTEM = (
    "You are JARVIS, a desktop assistant. Decide whether the user's request needs a tool.\n"
    "Tools:\n"
    "- open_app(app): launch an application by name.\n"
    "- set_volume(level): set system volume, integer 0-100 (mute = 0, max = 100).\n"
    "- search_files(query): search the user's files; query = a few keywords.\n"
    "If no tool is needed, use tool \"none\" and put a short spoken answer in \"answer\".\n"
    "Reply with JSON only."
)
TOOL_SCHEMA = {
    "anyOf": [
        {"type": "object", "properties": {"tool": {"const": "open_app"},
         "args": {"type": "object", "properties": {"app": {"type": "string"}},
                  "required": ["app"], "additionalProperties": False}},
         "required": ["tool", "args"], "additionalProperties": False},
        {"type": "object", "properties": {"tool": {"const": "set_volume"},
         "args": {"type": "object", "properties": {"level": {"type": "integer", "minimum": 0, "maximum": 100}},
                  "required": ["level"], "additionalProperties": False}},
         "required": ["tool", "args"], "additionalProperties": False},
        {"type": "object", "properties": {"tool": {"const": "search_files"},
         "args": {"type": "object", "properties": {"query": {"type": "string"}},
                  "required": ["query"], "additionalProperties": False}},
         "required": ["tool", "args"], "additionalProperties": False},
        {"type": "object", "properties": {"tool": {"const": "none"}, "answer": {"type": "string"}},
         "required": ["tool", "answer"], "additionalProperties": False},
    ]
}
# (prompt, expected tool, checker on the parsed object)
TOOL_CASES = [
    ("Open Spotify.", "open_app", lambda o: "spotify" in o["args"]["app"].lower()),
    ("Could you launch the calculator for me?", "open_app", lambda o: "calc" in o["args"]["app"].lower()),
    ("Start Visual Studio Code please.", "open_app", lambda o: "code" in o["args"]["app"].lower()),
    ("Turn the volume down to 20 percent.", "set_volume", lambda o: o["args"]["level"] == 20),
    ("Mute the sound.", "set_volume", lambda o: o["args"]["level"] == 0),
    ("Crank the volume all the way up.", "set_volume", lambda o: o["args"]["level"] == 100),
    ("Find my tax return PDF from last year.", "search_files", lambda o: "tax" in o["args"]["query"].lower()),
    ("Where did I save the photos from the Goa trip?", "search_files", lambda o: "goa" in o["args"]["query"].lower()),
    ("What's the capital of Japan?", "none", lambda o: "tokyo" in o["answer"].lower()),
    ("How many minutes are there in three hours?", "none", lambda o: "180" in o["answer"]),
]


def validate(o) -> bool:
    if not isinstance(o, dict) or o.get("tool") not in {"open_app", "set_volume", "search_files", "none"}:
        return False
    t = o["tool"]
    try:
        if t == "none":
            return isinstance(o.get("answer"), str)
        a = o["args"]
        if t == "set_volume":
            return isinstance(a["level"], int) and 0 <= a["level"] <= 100
        return isinstance(a["app" if t == "open_app" else "query"], str)
    except (KeyError, TypeError):
        return False


def tool_check(constrained: bool) -> dict:
    valid = correct = 0
    lat = []
    details = []
    for prompt, tool, check in TOOL_CASES:
        body = {"messages": [{"role": "system", "content": TOOL_SYSTEM}, {"role": "user", "content": prompt}],
                "temperature": 0, "max_tokens": 96, "chat_template_kwargs": NO_THINK}
        if constrained:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "tool_call", "schema": TOOL_SCHEMA}}
        t0 = time.perf_counter()
        r = requests.post(URL + "/v1/chat/completions", json=body, timeout=600).json()
        lat.append(time.perf_counter() - t0)
        out = r["choices"][0]["message"].get("content") or ""
        txt = re.sub(r"^```(json)?|```$", "", out.strip()).strip()
        ok_valid = ok_correct = False
        try:
            o = json.loads(txt)
            ok_valid = validate(o)
            ok_correct = ok_valid and o["tool"] == tool and bool(check(o))
        except Exception:
            pass
        valid += ok_valid
        correct += ok_correct
        details.append({"prompt": prompt, "out": out[:200], "valid": ok_valid, "correct": ok_correct})
    n = len(TOOL_CASES)
    return {"valid_pct": round(100 * valid / n), "correct_pct": round(100 * correct / n),
            "median_latency_s": median(lat), "details": details}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--backend", choices=list(SERVERS), default="cpu")
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--ctx", type=int, default=4096)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--no-tools", action="store_true")
    a = ap.parse_args()

    cond = wait_for_quiet(label=f"server {a.model} {a.backend}")
    log = DATA_ROOT / "logs" / f"server_{a.model}_{a.backend}.log"
    srv = start_server(a.model, a.backend, a.threads, a.ctx, log)
    row = {"model": a.model, "backend": a.backend, "threads": a.threads, "ctx": a.ctx,
           "reasoning": "off (--reasoning off + chat_template_kwargs.enable_thinking=false)",
           "cmd": " ".join(srv._cmd), "load_s": srv._load_s, "conditions": cond}
    try:
        with PeakMem(srv.pid) as pm:
            row["system_prompt_tokens"] = count_tokens(SYSTEM_PROMPT)
            sysmsg = {"role": "system", "content": SYSTEM_PROMPT}
            stream_chat([sysmsg, {"role": "user", "content": "hi"}], cache_prompt=False, max_tokens=8)  # warmup
            cold, warm = [], []
            for i in range(a.runs):
                c = stream_chat([sysmsg, {"role": "user", "content": Q1}], cache_prompt=False)
                cold.append(c)
                # turn 1 with cache on (fills the slot), then turn 2 re-uses the prefix
                t1 = stream_chat([sysmsg, {"role": "user", "content": Q1}], cache_prompt=True)
                w = stream_chat([sysmsg, {"role": "user", "content": Q1},
                                 {"role": "assistant", "content": t1["text"]},
                                 {"role": "user", "content": Q2}], cache_prompt=True)
                warm.append(w)
            # sanity check: tiny prompt, no system prompt (comparable to a bare chat test)
            short = [stream_chat([{"role": "user", "content": Q1}], cache_prompt=False) for _ in range(a.runs)]
            for name, runs in (("cold", cold), ("warm_turn2", warm), ("short_no_system", short)):
                row[name] = {k: median([r[k] for r in runs]) for k in
                             ("ttft_s", "first_sentence_s", "total_s", "prompt_n", "prompt_tps", "gen_tps",
                              "cache_n", "reasoning_chars")}
                row[name]["sample_text"] = runs[-1]["text"][:300]
            if not a.no_tools:
                row["tools_constrained"] = tool_check(True)
                row["tools_unconstrained"] = tool_check(False)
        row["peak_rss_mb"] = round(pm.peak_rss / 2**20, 1)
        row["sys_avail_drop_mb"] = pm.sys_drop_mb
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=20)
        except subprocess.TimeoutExpired:
            srv.kill()
    append_jsonl("llm_server", row)
    brief = {k: row[k] for k in ("model", "backend", "threads", "system_prompt_tokens", "cold", "warm_turn2", "short_no_system",
                                 "peak_rss_mb", "sys_avail_drop_mb") if k in row}
    for k in ("tools_constrained", "tools_unconstrained"):
        if k in row:
            brief[k] = {kk: row[k][kk] for kk in ("valid_pct", "correct_pct", "median_latency_s")}
    brief["noisy"] = cond["noisy"]
    print(json.dumps(brief, indent=1))


if __name__ == "__main__":
    main()
