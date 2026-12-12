"""Audio primitives shared by engines: mono int16 PCM chunks and level metering.

Kept dependency-free (stdlib ``array``) for now; real engines will convert to numpy/float32
at their own boundary.
"""

from __future__ import annotations

import functools
import math
from array import array
from dataclasses import dataclass

LEVEL_HZ = 30  # audio.level rate promised by the protocol


@dataclass(frozen=True, slots=True)
class AudioChunk:
    """Mono signed 16-bit little-endian PCM."""

    pcm: bytes
    sample_rate: int

    @property
    def num_samples(self) -> int:
        return len(self.pcm) // 2

    @property
    def duration(self) -> float:
        return self.num_samples / self.sample_rate

    def samples(self) -> array:
        a = array("h")
        a.frombytes(self.pcm[: self.num_samples * 2])
        return a

    @classmethod
    def from_samples(cls, samples: array, sample_rate: int) -> AudioChunk:
        return cls(samples.tobytes(), sample_rate)


def rms(samples: array) -> float:
    """Linear RMS of int16 samples, normalised so full scale == 1.0 (clamped to [0, 1])."""
    n = len(samples)
    if n == 0:
        return 0.0
    acc = 0
    for s in samples:
        acc += s * s
    return min(1.0, math.sqrt(acc / n) / 32768.0)


def frames(chunk: AudioChunk, frame_hz: int = LEVEL_HZ) -> list[AudioChunk]:
    """Split a chunk into ~1/frame_hz second frames (last one may be shorter)."""
    step = max(1, chunk.sample_rate // frame_hz) * 2
    return [AudioChunk(chunk.pcm[i : i + step], chunk.sample_rate) for i in range(0, len(chunk.pcm), step)]


_LOOP_SECONDS = 10.0


@functools.lru_cache(maxsize=8)
def _speechlike_loop(sample_rate: int, amplitude: float) -> bytes:
    n = int(_LOOP_SECONDS * sample_rate)
    out = array("h", bytes(2 * n))
    two_pi = 2 * math.pi
    for i in range(n):
        t = i / sample_rate
        env = abs(math.sin(two_pi * 2.1 * t)) * (0.55 + 0.45 * math.sin(two_pi * 0.37 * t) ** 2)
        carrier = 0.6 * math.sin(two_pi * 170 * t) + 0.4 * math.sin(two_pi * 523 * t)
        out[i] = int(32767 * amplitude * env * carrier)
    return out.tobytes()


def synth_speechlike(duration: float, sample_rate: int, t0: float = 0.0, amplitude: float = 0.3) -> AudioChunk:
    """Deterministic speech-like test signal: two tones with a ~4 Hz syllable envelope.

    Used by the mock microphone and mock TTS so the UI orb has something realistic to react to.
    ``t0`` is the absolute start time so consecutive chunks join smoothly. The waveform is a
    10 s loop computed once per (rate, amplitude), so generating audio costs ~nothing.
    """
    loop = _speechlike_loop(sample_rate, amplitude)
    n_bytes = 2 * int(duration * sample_rate)
    start = 2 * (int(t0 * sample_rate) % (len(loop) // 2))
    out = bytearray()
    while len(out) < n_bytes:
        piece = loop[start : start + n_bytes - len(out)]
        out += piece
        start = 0
    return AudioChunk(bytes(out), sample_rate)
