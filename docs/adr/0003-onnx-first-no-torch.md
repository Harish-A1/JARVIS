# ADR-0003: ONNX Runtime / llama.cpp / sherpa-onnx at runtime; no PyTorch

* Status: Accepted
* Date: 2026-12-12

## Context
Only ~3 GB of RAM is typically free. Importing `torch` alone costs ~1 GB resident and pulls in
large DLLs; most reference speech implementations (Whisper, Kokoro, Silero) default to PyTorch.
The same models are available as ONNX (sherpa-onnx, kokoro-onnx, Silero ONNX) or GGUF (llama.cpp).

## Decision
The runtime path (anything imported by `jarvis_core` when serving) must not depend on `torch`,
`transformers` or `tensorflow`. Use:
* **llama.cpp** (`llama-server`) for LLMs,
* **sherpa-onnx** for STT (Parakeet / Moonshine / Whisper ONNX) and Silero VAD,
* **ONNX Runtime** (directly or via kokoro-onnx / sherpa-onnx) for TTS and, later, embeddings.

Heavy engine imports happen lazily inside the backend factory so unused engines cost nothing.
`numpy` is acceptable when a real engine needs it. PyTorch is fine in throwaway tooling (model
conversion, offline experiments) kept in separate venvs.

## Consequences
* + Hundreds of MB to ~1 GB saved; faster startup; int8 quantised models readily available.
* + ONNX Runtime and llama.cpp are well optimised for AVX2 CPUs like Zen 3.
* − Some new models appear first (or only) in PyTorch; they must be exported or wait for ONNX/GGUF.
* − Fewer knobs than research code (e.g. some TTS voice-cloning features).
* Enforced by `core/tests/test_runtime_deps.py`: imports the core and builds every engine, then asserts
  that `torch`, `tensorflow`, `transformers` and `jax` are not in `sys.modules`.

## Alternatives considered
* **PyTorch CPU** — most flexible, but the RAM cost alone breaks the budget.
* **DirectML / ROCm acceleration** — no ROCm for Vega 7 on Windows; DirectML could be evaluated
  later for ONNX models, but shares the same memory bandwidth.
