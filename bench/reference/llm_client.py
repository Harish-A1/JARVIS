"""Reference: talk to llama-server (OpenAI-compatible) from jarvis-core.

    pip install requests
Start the server first (see docs/benchmarks/README.md for the measured default), e.g.:
    data\\bin\\llama-b13171-vulkan\\llama-server.exe ^
        -m data\\models\\llm\\Qwen3.5-2B-Q4_K_M.gguf ^
        --port 8080 -c 4096 -t 6 -ngl 99 -np 1 --jinja --no-webui

Key points measured in Phase 0:
  * Qwen3.5 thinks by default; pass chat_template_kwargs={"enable_thinking": False}
    or the first spoken token arrives seconds later.
  * Keep -np 1 and cache_prompt=True so the long system prompt and earlier turns are
    reused from the KV cache on the next turn (prompt_n in the response timings
    tells you how many tokens were actually re-processed).
  * Stream and cut at sentence boundaries so TTS can start on the first sentence.
  * For tool calls, constrain output with response_format=json_schema (grammar) –
    small models then always emit parseable JSON.
"""
from __future__ import annotations

import json
import re
from typing import Iterator

import requests

BASE_URL = "http://127.0.0.1:8080"
NO_THINK = {"enable_thinking": False}
_SENT_END = re.compile(r"(?<=[.!?])\s+")


def stream_sentences(messages: list[dict], max_tokens: int = 200, temperature: float = 0.7) -> Iterator[str]:
    """Yield the assistant reply sentence by sentence as it streams."""
    body = {"messages": messages, "stream": True, "max_tokens": max_tokens,
            "temperature": temperature, "top_p": 0.8, "cache_prompt": True,
            "chat_template_kwargs": NO_THINK}
    buf = ""
    with requests.post(f"{BASE_URL}/v1/chat/completions", json=body, stream=True, timeout=300) as r:
        r.raise_for_status()
        for line in r.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data: "):
                continue
            data = line[6:]
            if data == "[DONE]":
                break
            for ch in json.loads(data).get("choices", []):
                buf += (ch.get("delta") or {}).get("content") or ""
            parts = _SENT_END.split(buf)
            for sent in parts[:-1]:
                if sent.strip():
                    yield sent.strip()
            buf = parts[-1]
    if buf.strip():
        yield buf.strip()


TOOL_SCHEMA = {  # one branch per tool + a "none" answer branch
    "anyOf": [
        {"type": "object", "properties": {"tool": {"const": "open_app"},
         "args": {"type": "object", "properties": {"app": {"type": "string"}},
                  "required": ["app"], "additionalProperties": False}},
         "required": ["tool", "args"], "additionalProperties": False},
        {"type": "object", "properties": {"tool": {"const": "set_volume"},
         "args": {"type": "object", "properties": {"level": {"type": "integer", "minimum": 0, "maximum": 100}},
                  "required": ["level"], "additionalProperties": False}},
         "required": ["tool", "args"], "additionalProperties": False},
        {"type": "object", "properties": {"tool": {"const": "none"}, "answer": {"type": "string"}},
         "required": ["tool", "answer"], "additionalProperties": False},
    ]
}


def route(user_text: str, system: str) -> dict:
    """Grammar-constrained tool routing: always returns a parsed dict."""
    body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user_text}],
            "temperature": 0, "max_tokens": 128, "chat_template_kwargs": NO_THINK,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "tool_call", "schema": TOOL_SCHEMA}}}
    r = requests.post(f"{BASE_URL}/v1/chat/completions", json=body, timeout=300)
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


if __name__ == "__main__":
    msgs = [{"role": "system", "content": "You are JARVIS. Answer in one or two short spoken sentences."},
            {"role": "user", "content": "Give me one tip for staying focused."}]
    for s in stream_sentences(msgs):
        print("SENTENCE:", s)
    print(route("Mute the sound.", "You are JARVIS. Pick a tool (open_app, set_volume) or none. JSON only."))
