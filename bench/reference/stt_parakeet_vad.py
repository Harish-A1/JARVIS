"""Reference: offline STT with Silero VAD + Parakeet TDT 0.6B v2 (int8) via sherpa-onnx.

Copy-paste starting point for jarvis-core. Pure ONNX Runtime (no torch).
    pip install sherpa-onnx==2.0.4 soundfile numpy
Models (outside the repo):
    data\\models\\stt\\sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8\\
        encoder.int8.onnx decoder.int8.onnx joiner.int8.onnx tokens.txt
    data\\models\\stt\\silero_vad.onnx
    (from https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models)

Usage:  python stt_parakeet_vad.py some_16k_mono.wav
In the live pipeline, feed microphone chunks (16 kHz float32) to ``feed()``; every
time VAD closes a speech segment (after ~0.4 s of silence) you get the transcript.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import sherpa_onnx

DATA = Path(os.environ.get("JARVIS_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
MODELS = DATA / "models" / "stt"
ASR_DIR = MODELS / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
SAMPLE_RATE = 16000


class SpeechToText:
    def __init__(self, num_threads: int = 4):
        self.rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(ASR_DIR / "encoder.int8.onnx"),
            decoder=str(ASR_DIR / "decoder.int8.onnx"),
            joiner=str(ASR_DIR / "joiner.int8.onnx"),
            tokens=str(ASR_DIR / "tokens.txt"),
            model_type="nemo_transducer",
            num_threads=num_threads,
        )
        vad_cfg = sherpa_onnx.VadModelConfig()
        vad_cfg.silero_vad.model = str(MODELS / "silero_vad.onnx")
        vad_cfg.silero_vad.threshold = 0.5
        vad_cfg.silero_vad.min_silence_duration = 0.4  # end-of-utterance hang-over (s)
        vad_cfg.silero_vad.min_speech_duration = 0.25
        vad_cfg.silero_vad.max_speech_duration = 20
        vad_cfg.sample_rate = SAMPLE_RATE
        self.vad = sherpa_onnx.VoiceActivityDetector(vad_cfg, buffer_size_in_seconds=60)
        self._buf = np.zeros(0, dtype=np.float32)

    def transcribe(self, samples: np.ndarray) -> str:
        """Decode one complete utterance (float32 mono 16 kHz)."""
        s = self.rec.create_stream()
        s.accept_waveform(SAMPLE_RATE, samples)
        self.rec.decode_stream(s)
        return s.result.text.strip()

    def feed(self, chunk: np.ndarray) -> list[str]:
        """Push audio; returns transcripts for any utterances VAD just closed."""
        self._buf = np.concatenate([self._buf, chunk.astype(np.float32)])
        win = 512  # Silero window at 16 kHz
        while len(self._buf) >= win:
            self.vad.accept_waveform(self._buf[:win])
            self._buf = self._buf[win:]
        out = []
        while not self.vad.empty():
            out.append(self.transcribe(np.array(self.vad.front.samples, dtype=np.float32)))
            self.vad.pop()
        return [t for t in out if t]

    def flush(self) -> list[str]:
        self.vad.flush()
        out = []
        while not self.vad.empty():
            out.append(self.transcribe(np.array(self.vad.front.samples, dtype=np.float32)))
            self.vad.pop()
        return [t for t in out if t]


if __name__ == "__main__":
    import soundfile as sf

    audio, sr = sf.read(sys.argv[1], dtype="float32")
    assert sr == SAMPLE_RATE, "resample to 16 kHz mono first"
    stt = SpeechToText()
    texts = stt.feed(audio) + stt.flush()
    print(" ".join(texts))
