#!/usr/bin/env bash
# Download everything the Phase 0 fast-track benchmarks need into the data dir
# (JARVIS_DATA_DIR, default <repo>/data). Run from Git Bash. Total ~6.5 GB. Re-runnable (curl -C - resumes).
set -euo pipefail
D=${JARVIS_DATA_DIR:-"$(cd "$(dirname "$0")/.." && pwd)/data"}
LLAMA_TAG=b13171
SHERPA=https://github.com/k2-fsa/sherpa-onnx/releases/download
mkdir -p "$D/bin" "$D/models/llm" "$D/models/stt" "$D/models/tts" "$D/dl"

# llama.cpp official Windows builds (CPU AVX2 + Vulkan)
for v in cpu vulkan; do
  [ -d "$D/bin/llama-$LLAMA_TAG-$v" ] && continue
  curl -sSL -C - -o "$D/dl/llama-$v.zip" \
    "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/llama-$LLAMA_TAG-bin-win-$v-x64.zip"
  mkdir -p "$D/bin/llama-$LLAMA_TAG-$v" && unzip -q -o "$D/dl/llama-$v.zip" -d "$D/bin/llama-$LLAMA_TAG-$v"
done

# LLMs (GGUF Q4_K_M, Apache-2.0)
for f in Qwen3.5-0.8B Qwen3.5-2B Qwen3.5-4B; do
  curl -sSL -C - --retry 5 -o "$D/models/llm/$f-Q4_K_M.gguf" \
    "https://huggingface.co/unsloth/$f-GGUF/resolve/main/$f-Q4_K_M.gguf"
done

# STT: Parakeet TDT 0.6B v2 int8 (CC-BY-4.0) + Silero VAD (MIT)
curl -sSL -o "$D/models/stt/silero_vad.onnx" "$SHERPA/asr-models/silero_vad.onnx"
a=sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8
[ -d "$D/models/stt/$a" ] || { curl -sSL -o "$D/dl/$a.tar.bz2" "$SHERPA/asr-models/$a.tar.bz2"; tar xjf "$D/dl/$a.tar.bz2" -C "$D/models/stt"; }

# TTS: Kokoro-82M v1.0 (Apache-2.0), int8 and fp32
for a in kokoro-int8-multi-lang-v1_0 kokoro-multi-lang-v1_0; do
  [ -d "$D/models/tts/$a" ] || { curl -sSL -o "$D/dl/$a.tar.bz2" "$SHERPA/tts-models/$a.tar.bz2"; tar xjf "$D/dl/$a.tar.bz2" -C "$D/models/tts"; }
done
echo "done -> $D"
