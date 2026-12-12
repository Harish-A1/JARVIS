"""Pluggable engine interfaces. Swap implementations via config without touching the pipeline.

Every engine is async, owns its own resources (``start``/``aclose``) and reports failures by
raising an :class:`EngineError` subclass whose ``code`` maps to a protocol error code.
Implementations live in :mod:`jarvis_core.backends`.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Literal, TypedDict

from .audio import AudioChunk
from .protocol import ErrorCode


# --------------------------------------------------------------------------- errors

class EngineError(Exception):
    code: str = ErrorCode.INTERNAL


class LLMUnavailableError(EngineError):
    """The LLM server cannot be reached (not running, wrong URL...)."""
    code = ErrorCode.LLM_UNAVAILABLE


class LLMError(EngineError):
    code = ErrorCode.LLM_ERROR


class STTError(EngineError):
    code = ErrorCode.STT_ERROR


class TTSError(EngineError):
    code = ErrorCode.TTS_ERROR


class AudioError(EngineError):
    code = ErrorCode.AUDIO_ERROR


# --------------------------------------------------------------------------- base

class Engine(ABC):
    #: Short identifier shown to the UI in ``hello.payload.backends``.
    name: str = "unnamed"

    async def start(self) -> None:
        """Load models / open devices. Called once before use."""

    async def aclose(self) -> None:
        """Release resources."""


# --------------------------------------------------------------------------- LLM

class ChatMessage(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class LLMChunk:
    text: str = ""
    #: Set on the last chunk when known: "stop" or "length".
    finish_reason: str | None = None


class LLMBackend(Engine):
    @abstractmethod
    def stream_chat(self, messages: Sequence[ChatMessage]) -> AsyncIterator[LLMChunk]:
        """Stream a reply. Raise :class:`LLMUnavailableError` / :class:`LLMError` on failure.
        Must stop promptly when the consuming task is cancelled."""

    async def health(self) -> bool:
        """Cheap reachability check (used for startup diagnostics only)."""
        return True


# --------------------------------------------------------------------------- STT

class STTStream(ABC):
    @abstractmethod
    async def accept(self, chunk: AudioChunk) -> str | None:
        """Feed captured audio. Return the new partial hypothesis if it changed, else None."""

    @abstractmethod
    async def finalize(self) -> str:
        """No more audio: return the final transcript (may be "")."""


class STTEngine(Engine):
    @abstractmethod
    def create_stream(self) -> STTStream:
        """One stream per utterance."""


# --------------------------------------------------------------------------- TTS

class TTSEngine(Engine):
    @abstractmethod
    def synthesize(self, text: str) -> AsyncIterator[AudioChunk]:
        """Synthesize one sentence, yielding audio as soon as it is available."""


# --------------------------------------------------------------------------- audio I/O

class AudioInput(Engine):
    """Microphone (or file / mock) capture."""

    def available(self) -> bool:
        """Is there something to capture from right now (e.g. a microphone is connected)?"""
        return True

    @abstractmethod
    def capture(self, stop: asyncio.Event) -> AsyncIterator[AudioChunk]:
        """Yield chunks in (roughly) real time until ``stop`` is set or the source ends."""


LevelCallback = Callable[[float], None]


class AudioOutput(Engine):
    """Speaker playback."""

    @abstractmethod
    async def play(self, chunk: AudioChunk, on_level: LevelCallback) -> None:
        """Queue ``chunk`` for playback, returning when the device has accepted it (it may still
        be buffered). Call ``on_level(rms)`` about every 1/30 s, in sync with what is audible."""

    async def drain(self) -> None:
        """End of a reply: wait until everything queued has been heard."""

    def abort(self) -> None:
        """Cancel: drop buffered audio immediately (synchronous, called from cancellation)."""
