# Third-party notices

The source code in this repository is MIT-licensed (see [LICENSE](LICENSE)). The components below
are **not redistributed here**: `scripts/setup.ps1`, pip, npm and cargo download them from their
publishers, and each stays under its own licence. npm, pip and cargo dependencies are likewise under
their own licences.

| Component | Used for | Licence | Source |
|---|---|---|---|
| llama.cpp | LLM server | MIT | https://github.com/ggml-org/llama.cpp |
| ONNX Runtime | speech model inference | MIT | https://github.com/microsoft/onnxruntime |
| sherpa-onnx | speech-to-text and text-to-speech runtime | Apache-2.0 | https://github.com/k2-fsa/sherpa-onnx |
| Qwen3.5 (GGUF conversion by Unsloth) | language model | Apache-2.0 | https://huggingface.co/Qwen/Qwen3.5-2B |
| NVIDIA Parakeet TDT 0.6B v2 | speech recognition model | CC-BY-4.0 (attribution: NVIDIA) | https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2 |
| Silero VAD | voice activity detection | MIT | https://github.com/snakers4/silero-vad |
| Kokoro-82M | speech synthesis model | Apache-2.0 | https://huggingface.co/hexgrad/Kokoro-82M |
| espeak-ng data (bundled with the Kokoro download and sherpa-onnx) | pronunciation data | GPL-3.0 | https://github.com/espeak-ng/espeak-ng |
| Tauri | desktop shell | MIT or Apache-2.0 | https://github.com/tauri-apps/tauri |
| cloudflared (only with `-Tunnel`) | internet access tunnel | Apache-2.0 | https://github.com/cloudflare/cloudflared |
| LibriSpeech (subset, fetched only by the benchmark scripts) | STT benchmark audio and transcripts | CC-BY-4.0 | https://www.openslr.org/12 |
