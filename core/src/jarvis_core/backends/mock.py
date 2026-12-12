"""Mock engines: let the whole pipeline (and the UI) run with no models and no microphone.

All timing is divided by ``speed`` so tests can run the realistic flow in milliseconds.

Mock LLM chat commands (handy for UI development):
  ``/error``  -> the LLM raises an error (exercises the ``error`` state)
  ``/long``   -> a long multi-sentence reply (exercises long speaking)
"""

from __future__ import annotations

import asyncio
import itertools
import re
import wave
from array import array
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

from ..audio import LEVEL_HZ, AudioChunk, frames, rms, synth_speechlike
from ..interfaces import (
    AudioError,
    AudioInput,
    AudioOutput,
    ChatMessage,
    LevelCallback,
    LLMBackend,
    LLMChunk,
    LLMError,
    STTEngine,
    STTStream,
    TTSEngine,
)

_TOKEN_RE = re.compile(r"\S+\s*")
_SYSTEM_NOTE_RE = re.compile(r"^\[[^\]\n]*\]\n")  # e.g. "[Local time: ...]\n"

DEMO_REPLIES = (
    "Certainly. I'm running in demo mode, so this answer comes from a mock language model. "
    "Once llama-server is connected, you'll get real answers.",
    "Good question. In demo mode I can't actually think, but I can show you how streaming text, "
    "speech and the orb animation fit together.",
    "All systems nominal. The mock voice is a synthetic signal, so the orb should pulse while I talk.",
)
LONG_REPLY = (
    "Here is a longer answer, so you can watch the speaking state for a while. "
    "Replies are split into sentences as they stream in. "
    "Each sentence is sent to the speech engine as soon as it is complete. "
    "That way I can start talking before the language model has finished writing. "
    "On this machine that matters, because generation is limited by memory bandwidth. "
    "That is the end of the long demo reply."
)


class _Timed:
    def __init__(self, speed: float = 1.0):
        if speed <= 0:
            raise ValueError("speed must be > 0")
        self.speed = speed

    async def _sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds / self.speed)

    def _pacer(self):
        """Real-time pacing against a deadline, so coarse OS timers (~15 ms on Windows) do not
        slow the stream down: ``await pace(t)`` waits until media time ``t`` is due."""
        loop = asyncio.get_running_loop()
        start = loop.time()

        async def pace(media_time: float) -> None:
            delay = start + media_time / self.speed - loop.time()
            # Sub-2 ms sleeps would be rounded up to a whole timer tick; yield and catch up later.
            await asyncio.sleep(delay if delay > 0.002 else 0)

        return pace


class MockLLM(_Timed, LLMBackend):
    name = "mock"

    def __init__(self, speed: float = 1.0, first_token_delay: float = 0.6, token_delay: float = 0.045):
        super().__init__(speed)
        self.first_token_delay = first_token_delay
        self.token_delay = token_delay
        self._cycle = itertools.cycle(DEMO_REPLIES)

    def reply_for(self, user_text: str) -> str:
        cmd = user_text.strip().lower()
        if cmd == "/long":
            return LONG_REPLY
        quoted = user_text.strip()
        if len(quoted) > 60:
            quoted = quoted[:57].rstrip() + "..."
        return f'You said: "{quoted}". {next(self._cycle)}'

    async def stream_chat(self, messages: Sequence[ChatMessage]) -> AsyncIterator[LLMChunk]:
        user_text = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        user_text = _SYSTEM_NOTE_RE.sub("", user_text)
        pace = self._pacer()
        t = self.first_token_delay
        await pace(t)
        if user_text.strip().lower() == "/error":
            raise LLMError("Simulated LLM failure (you typed /error).")
        for tok in _TOKEN_RE.findall(self.reply_for(user_text)):
            yield LLMChunk(tok)
            t += self.token_delay
            await pace(t)
        yield LLMChunk(finish_reason="stop")


class _MockSTTStream(STTStream):
    WORDS_PER_SECOND = 2.5

    def __init__(self, script: str):
        self._words = script.split()
        self._audio_seconds = 0.0
        self._shown = 0

    async def accept(self, chunk: AudioChunk) -> str | None:
        self._audio_seconds += chunk.duration
        k = min(len(self._words), int(self._audio_seconds * self.WORDS_PER_SECOND))
        if k != self._shown:
            self._shown = k
            return " ".join(self._words[:k])
        return None

    async def finalize(self) -> str:
        # Too short a press counts as "nothing heard".
        return " ".join(self._words) if self._audio_seconds >= 0.3 else ""


class MockSTT(STTEngine):
    """Pretends the user said ``script``, revealed progressively as audio arrives."""

    name = "mock"

    def __init__(self, script: str = "What's the weather like today?"):
        self.script = script

    def create_stream(self) -> STTStream:
        return _MockSTTStream(self.script)


class MockTTS(_Timed, TTSEngine):
    """Synthetic speech-like audio, ~0.35 s per word, delivered in 0.25 s chunks."""

    name = "mock"
    SAMPLE_RATE = 16_000
    SECONDS_PER_WORD = 0.35
    CHUNK_SECONDS = 0.25

    def __init__(self, speed: float = 1.0, first_chunk_delay: float = 0.15):
        super().__init__(speed)
        self.first_chunk_delay = first_chunk_delay

    async def start(self) -> None:
        await asyncio.to_thread(synth_speechlike, 0.01, self.SAMPLE_RATE)  # build waveform cache

    async def synthesize(self, text: str) -> AsyncIterator[AudioChunk]:
        total = max(0.4, len(text.split()) * self.SECONDS_PER_WORD)
        await self._sleep(self.first_chunk_delay)
        t = 0.0
        while t < total:
            d = min(self.CHUNK_SECONDS, total - t)
            yield synth_speechlike(d, self.SAMPLE_RATE, t0=t)
            t += d


class MockAudioInput(_Timed, AudioInput):
    """A 'microphone' that hears synthetic speech until stopped (or ``max_seconds``)."""

    name = "mock"
    SAMPLE_RATE = 16_000

    def __init__(self, speed: float = 1.0, max_seconds: float = 30.0):
        super().__init__(speed)
        self.max_seconds = max_seconds

    async def start(self) -> None:
        await asyncio.to_thread(synth_speechlike, 0.01, self.SAMPLE_RATE, 0.0, 0.2)

    async def capture(self, stop: asyncio.Event) -> AsyncIterator[AudioChunk]:
        frame = 1 / LEVEL_HZ
        pace = self._pacer()
        t = 0.0
        while not stop.is_set() and t < self.max_seconds:
            yield synth_speechlike(frame, self.SAMPLE_RATE, t0=t, amplitude=0.2)
            t += frame
            await pace(t)


class WavAudioInput(_Timed, AudioInput):
    """Plays a 16-bit PCM WAV file as if it were the microphone (real-time paced).

    Lets the voice path be exercised without a working mic. Capture ends at EOF.
    """

    name = "wav"

    def __init__(self, path: str | Path, speed: float = 1.0):
        super().__init__(speed)
        self.path = Path(path)

    async def start(self) -> None:
        if not self.path.is_file():
            raise AudioError(f"WAV input not found: {self.path}")

    def _load(self) -> AudioChunk:
        try:
            with wave.open(str(self.path), "rb") as w:
                if w.getsampwidth() != 2:
                    raise AudioError(f"{self.path}: only 16-bit PCM WAV is supported")
                channels, rate = w.getnchannels(), w.getframerate()
                data = array("h")
                data.frombytes(w.readframes(w.getnframes()))
        except (OSError, wave.Error) as e:
            raise AudioError(f"cannot read {self.path}: {e}") from e
        if channels > 1:  # downmix to mono
            data = array("h", (sum(data[i : i + channels]) // channels for i in range(0, len(data), channels)))
        return AudioChunk.from_samples(data, rate)

    async def capture(self, stop: asyncio.Event) -> AsyncIterator[AudioChunk]:
        clip = await asyncio.to_thread(self._load)
        pace = self._pacer()
        t = 0.0
        for frame in frames(clip):
            if stop.is_set():
                return
            yield frame
            t += frame.duration
            await pace(t)


class MockAudioOutput(_Timed, AudioOutput):
    """A 'speaker' that just waits for the audio's duration and reports levels."""

    name = "mock"

    async def play(self, chunk: AudioChunk, on_level: LevelCallback) -> None:
        pace = self._pacer()
        t = 0.0
        for frame in frames(chunk):
            on_level(rms(frame.samples()))
            t += frame.duration
            await pace(t)
