# ADR-0002: LLM runs in llama-server, accessed via the OpenAI-compatible API

* Status: Accepted
* Date: 2026-12-12

## Context
The LLM is the largest and most frequently swapped component (model, quantisation, CPU vs Vulkan
build, maybe a remote/cloud endpoint later). llama.cpp is the most efficient runtime for CPU and
Vulkan on this hardware and ships `llama-server`, which exposes an OpenAI-compatible HTTP API with
streaming (SSE) and automatic prefix (KV) caching.

## Decision
Run the LLM as a separate `llama-server` process. The core talks to it only through
`POST {base_url}/chat/completions` with `stream: true` (`OpenAICompatLLM`). The base URL, model
name and optional API key are configuration (`--llm-url`, `--llm-model`, `JARVIS_LLM_API_KEY`).
Defaults: `http://127.0.0.1:8080/v1`, `max_tokens 512`, and `--reasoning off`, which sends
llama-server's `chat_template_kwargs: {"enable_thinking": false}` so reasoning models answer
directly (`--reasoning auto` sends nothing, for strict APIs).

## Consequences
* + Any OpenAI-compatible server is a drop-in replacement (LM Studio, Ollama `/v1`, vLLM, cloud).
* + The LLM can be restarted, upgraded or switched between the CPU and Vulkan builds independently;
  a crash there does not take down the core or UI.
* + Prefix caching works for free: measured 6–45 new prompt tokens per turn with history.
* + If the server is down, the core keeps running and reports `llm_unavailable` per turn.
* − One more process to manage. Phase 1 decides whether the core launches it on demand.
* − HTTP/SSE adds ~ms overhead per token, negligible next to 40–50 ms/token generation.
* − Server-specific knobs (`chat_template_kwargs`, `cache_prompt`, grammar) are passed as
  extra body fields and may be rejected by strict endpoints → keep them configurable.

## Alternatives considered
* **llama-cpp-python in-process** — one less process, but couples crashes and RAM to the core,
  lags upstream llama.cpp, and Vulkan wheels are awkward to build on Windows.
* **Ollama** — convenient, but an extra daemon and model store; still usable via its `/v1` API.
* **ONNX Runtime GenAI** — fewer ready-made quantised models; no clear advantage on this CPU.
