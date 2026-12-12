"""Reference: Kokoro-82M v1.0 TTS via sherpa-onnx, sentence by sentence.

Copy-paste starting point for jarvis-core. Pure ONNX Runtime (no torch).
    pip install sherpa-onnx==2.0.4 numpy soundfile
Model (outside the repo), from https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models:
    data\\models\\tts\\kokoro-multi-lang-v1_0\\   (fp32; see README for int8 vs fp32)
        model.onnx voices.bin tokens.txt espeak-ng-data\\ lexicon-us-en.txt lexicon-gb-en.txt lexicon-zh.txt

Speaker ids (sherpa-onnx kokoro-multi-lang-v1_0 order): 3 = af_heart (US female, best
quality), 26 = bm_george (UK male, the "butler" option). Output is 24 kHz float32 mono.

Usage:  python tts_kokoro.py "Hello there. This is JARVIS." out.wav
In jarvis-core, call ``speak()`` once per sentence coming out of the LLM stream and
queue the returned audio for playback, so speech starts after the first sentence.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import sherpa_onnx

# fp32 is the default: on this Zen 3 CPU the int8 export is ~3x SLOWER (RTF ~1.5).
DATA = Path(os.environ.get("JARVIS_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
MODEL_DIR = DATA / "models" / "tts" / "kokoro-multi-lang-v1_0"
MODEL_FILE = "model.onnx"  # int8 variant: kokoro-int8-multi-lang-v1_0\model.int8.onnx


class TextToSpeech:
    def __init__(self, model_dir: Path = MODEL_DIR, num_threads: int = 4, speaker_id: int = 3):
        m = model_dir
        cfg = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=str(m / MODEL_FILE),
                    voices=str(m / "voices.bin"),
                    tokens=str(m / "tokens.txt"),
                    data_dir=str(m / "espeak-ng-data"),
                    # US first, GB fills gaps ("minutes" is missing from the US list).
                    # Words in neither lexicon are silently SKIPPED by sherpa-onnx 2.0.4,
                    # e.g. uncommon personal names - see docs/benchmarks/README.md.
                    lexicon=f"{m / 'lexicon-us-en.txt'},{m / 'lexicon-gb-en.txt'},{m / 'lexicon-zh.txt'}",
                    lang="en-us",
                ),
                num_threads=num_threads,
                provider="cpu",
            ),
            max_num_sentences=1,
        )
        self.tts = sherpa_onnx.OfflineTts(cfg)
        self.sid = speaker_id
        self.sample_rate = self.tts.sample_rate

    def speak(self, sentence: str, speed: float = 1.0) -> np.ndarray:
        """Synthesize one sentence -> float32 samples at self.sample_rate."""
        audio = self.tts.generate(sentence, sid=self.sid, speed=speed)
        return np.asarray(audio.samples, dtype=np.float32)


if __name__ == "__main__":
    import soundfile as sf

    tts = TextToSpeech()
    samples = tts.speak(sys.argv[1] if len(sys.argv) > 1 else "Good evening. All systems are online.")
    sf.write(sys.argv[2] if len(sys.argv) > 2 else "out.wav", samples, tts.sample_rate)
