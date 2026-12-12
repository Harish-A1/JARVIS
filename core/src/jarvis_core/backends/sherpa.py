"""Real speech engines on sherpa-onnx (ONNX Runtime, no torch). Requires the ``voice`` extra.

* :class:`KokoroTTS`   Kokoro-82M (multi-lang v1.0 export), 24 kHz, one sentence per call.
* :class:`ParakeetSTT` NVIDIA Parakeet-TDT 0.6B v2 (int8) offline transducer + Silero VAD gate.

Models live in the data directory (``<data>/models``); paths come from ``config/jarvis.toml``.
Reference code and measurements: ``bench/reference/`` and ``docs/benchmarks/`` (Phase 0).
Inference is blocking C++ and runs in worker threads so the event loop keeps streaming events.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from pathlib import Path

import numpy as np
import sherpa_onnx

from ..audio import AudioChunk
from ..interfaces import STTEngine, STTError, STTStream, TTSEngine, TTSError

log = logging.getLogger(__name__)

# Speaker order of sherpa-onnx's kokoro-multi-lang-v1_0 / kokoro-int8-multi-lang-v1_0 export
# (English voices; later ids are other languages). Any integer id also works.
KOKORO_VOICES = (
    "af_alloy af_aoede af_bella af_heart af_jessica af_kore af_nicole af_nova af_river af_sarah "
    "af_sky am_adam am_echo am_eric am_fenrir am_liam am_michael am_onyx am_puck am_santa "
    "bf_alice bf_emma bf_isabella bf_lily bm_daniel bm_fable bm_george bm_lewis"
).split()


def _require(path: Path, what: str, err: type[Exception]) -> Path:
    if not path.exists():
        raise err(f"{what} not found: {path}")
    return path


def to_float32(chunk: AudioChunk) -> np.ndarray:
    return np.frombuffer(chunk.pcm, dtype=np.int16).astype(np.float32) / 32768.0


def resample_linear(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or len(x) == 0:
        return x
    n = int(round(len(x) * dst / src))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


# --------------------------------------------------------------------------- TTS

class KokoroTTS(TTSEngine):
    name = "kokoro"

    def __init__(self, model_dir: str, voice: str = "bm_george", speed: float = 1.0,
                 threads: int = 2, lang: str = "en-us"):
        self.model_dir = Path(model_dir)
        self.voice = voice
        self.speed = speed
        self.threads = threads
        self.lang = lang
        self.sid = self._speaker_id(voice)
        self._tts: sherpa_onnx.OfflineTts | None = None
        self.sample_rate = 24_000

    @staticmethod
    def _speaker_id(voice: str) -> int:
        if voice.strip().isdigit():
            return int(voice)
        try:
            return KOKORO_VOICES.index(voice.strip())
        except ValueError:
            raise TTSError(f"unknown Kokoro voice {voice!r}; use one of {', '.join(KOKORO_VOICES)} "
                           "or a numeric speaker id") from None

    def _load(self) -> sherpa_onnx.OfflineTts:
        m = self.model_dir
        _require(m, "Kokoro model dir", TTSError)
        model = next((p for p in (m / "model.int8.onnx", m / "model.onnx") if p.is_file()), None)
        if model is None:
            raise TTSError(f"no model.onnx in {m}")
        # sherpa-onnx 2.0.4 silently SKIPS words missing from the lexicon (no espeak fallback);
        # the GB lexicon fills many US gaps (e.g. "minutes"). Watch stderr for "OOV word skipped".
        # English only (zh lexicon dropped: -15 MB, faster load, identical English output).
        lexicons = [str(p) for p in (m / "lexicon-us-en.txt", m / "lexicon-gb-en.txt") if p.is_file()]
        cfg = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=str(model),
                    voices=str(_require(m / "voices.bin", "voices.bin", TTSError)),
                    tokens=str(_require(m / "tokens.txt", "tokens.txt", TTSError)),
                    data_dir=str(_require(m / "espeak-ng-data", "espeak-ng-data", TTSError)),
                    lexicon=",".join(lexicons),
                    lang=self.lang,
                ),
                num_threads=self.threads,
                provider="cpu",
            ),
            max_num_sentences=1,
        )
        t0 = time.perf_counter()
        tts = sherpa_onnx.OfflineTts(cfg)
        if self.sid >= tts.num_speakers:
            raise TTSError(f"voice id {self.sid} out of range (model has {tts.num_speakers} speakers)")
        log.info("Kokoro loaded from %s in %.1f s (voice %s, %d threads)",
                 model.name, time.perf_counter() - t0, self.voice, self.threads)
        return tts

    async def start(self) -> None:
        self._tts = await asyncio.to_thread(self._load)
        self.sample_rate = self._tts.sample_rate

    def _generate(self, text: str) -> np.ndarray:
        assert self._tts is not None
        audio = self._tts.generate(text, sid=self.sid, speed=self.speed)
        return np.asarray(audio.samples, dtype=np.float32)

    async def synthesize(self, text: str) -> AsyncIterator[AudioChunk]:
        if self._tts is None:
            raise TTSError("Kokoro TTS not started")
        t0 = time.perf_counter()
        try:
            samples = await asyncio.to_thread(self._generate, text)
        except Exception as e:  # sherpa raises RuntimeError on bad input
            raise TTSError(f"Kokoro failed on {text[:40]!r}: {e}") from e
        dur = len(samples) / self.sample_rate
        log.debug("TTS %.2f s audio in %.2f s (RTF %.2f): %s", dur, time.perf_counter() - t0,
                  (time.perf_counter() - t0) / max(dur, 1e-6), text[:60])
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
        yield AudioChunk(pcm.tobytes(), self.sample_rate)


# --------------------------------------------------------------------------- STT

class _ParakeetStream(STTStream):
    PARTIAL_EVERY_S = 1.0

    def __init__(self, engine: ParakeetSTT):
        self.engine = engine
        self._parts: list[np.ndarray] = []
        self._samples = 0
        self._rate = 16_000
        self._partial_task: asyncio.Task[str] | None = None
        self._last_partial_at = 0
        self._partial = ""

    def _audio(self) -> np.ndarray:
        return np.concatenate(self._parts) if self._parts else np.zeros(0, np.float32)

    async def accept(self, chunk: AudioChunk) -> str | None:
        self._rate = chunk.sample_rate
        self._parts.append(to_float32(chunk))
        self._samples += chunk.num_samples
        changed = None
        if self._partial_task is not None and self._partial_task.done():
            try:
                text = self._partial_task.result()
            except Exception as e:  # partials are best-effort
                log.debug("partial decode failed: %s", e)
                text = self._partial
            self._partial_task = None
            if text and text != self._partial:
                self._partial = changed = text
        # Re-decode the whole utterance about once a second, in the background.
        if (self._partial_task is None
                and self._samples - self._last_partial_at >= self.PARTIAL_EVERY_S * self._rate):
            self._last_partial_at = self._samples
            self._partial_task = asyncio.create_task(
                asyncio.to_thread(self.engine.decode, self._audio(), self._rate))
        return changed

    async def finalize(self) -> str:
        if self._partial_task is not None:
            self._partial_task.cancel()
            await asyncio.gather(self._partial_task, return_exceptions=True)
        audio = self._audio()
        if len(audio) < 0.25 * self._rate:
            return ""
        if not await asyncio.to_thread(self.engine.has_speech, audio, self._rate):
            log.info("STT: no speech detected in %.1f s of audio", len(audio) / self._rate)
            return ""
        t0 = time.perf_counter()
        try:
            text = await asyncio.to_thread(self.engine.decode, audio, self._rate)
        except Exception as e:
            raise STTError(f"Parakeet failed: {e}") from e
        log.info("STT %.1f s audio in %.2f s: %r", len(audio) / self._rate, time.perf_counter() - t0, text)
        return text


class ParakeetSTT(STTEngine):
    name = "parakeet"
    SAMPLE_RATE = 16_000

    def __init__(self, model_dir: str, vad_model: str = "", threads: int = 4):
        self.model_dir = Path(model_dir)
        self.vad_model = Path(vad_model) if vad_model else None
        self.threads = threads
        self._rec: sherpa_onnx.OfflineRecognizer | None = None

    def _load(self) -> sherpa_onnx.OfflineRecognizer:
        m = _require(self.model_dir, "Parakeet model dir", STTError)

        def pick(stem: str) -> str:
            for name in (f"{stem}.int8.onnx", f"{stem}.onnx"):
                if (m / name).is_file():
                    return str(m / name)
            raise STTError(f"{stem}.onnx not found in {m}")

        if self.vad_model is not None:
            _require(self.vad_model, "Silero VAD model", STTError)
        t0 = time.perf_counter()
        rec = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=pick("encoder"), decoder=pick("decoder"), joiner=pick("joiner"),
            tokens=str(_require(m / "tokens.txt", "tokens.txt", STTError)),
            model_type="nemo_transducer", num_threads=self.threads,
        )
        log.info("Parakeet loaded in %.1f s (%d threads)%s", time.perf_counter() - t0, self.threads,
                 ", Silero VAD gate on" if self.vad_model else "")
        return rec

    async def start(self) -> None:
        self._rec = await asyncio.to_thread(self._load)

    def create_stream(self) -> STTStream:
        if self._rec is None:
            raise STTError("Parakeet STT not started")
        return _ParakeetStream(self)

    def decode(self, audio: np.ndarray, rate: int) -> str:
        """Blocking: transcribe one complete utterance."""
        assert self._rec is not None
        s = self._rec.create_stream()
        s.accept_waveform(rate, audio)  # sherpa resamples to 16 kHz if needed
        self._rec.decode_stream(s)
        return s.result.text.strip()

    def has_speech(self, audio: np.ndarray, rate: int) -> bool:
        """Blocking: Silero VAD over the utterance. True if no VAD is configured."""
        if self.vad_model is None:
            return True
        audio = resample_linear(audio, rate, self.SAMPLE_RATE)
        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(self.vad_model)
        cfg.silero_vad.threshold = 0.5
        cfg.silero_vad.min_silence_duration = 0.3
        cfg.silero_vad.min_speech_duration = 0.2
        cfg.sample_rate = self.SAMPLE_RATE
        cfg.num_threads = 1
        vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=max(30, int(len(audio) / 16000) + 5))
        win = cfg.silero_vad.window_size or 512
        found = False
        for i in range(0, len(audio) - win + 1, win):
            vad.accept_waveform(audio[i : i + win])
            if vad.is_speech_detected() or not vad.empty():
                found = True
                break
        if not found:
            vad.flush()
            found = not vad.empty()
        return found
