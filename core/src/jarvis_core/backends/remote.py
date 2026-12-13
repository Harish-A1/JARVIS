"""Microphone and speaker of one connected client (the phone app), streamed over its WebSocket.

One instance of each per client that declares the ``audio_stream`` capability. See protocol/README.md
§9 for the frame format.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

from ..audio import LEVEL_HZ, AudioChunk, rms
from ..interfaces import AudioInput, AudioOutput, LevelCallback

MIC_RATE = 16_000
_IDLE_TIMEOUT_S = 10.0  # no frames for this long: the client is gone or stopped recording
_FRAME_S = 0.1  # downlink frame length
_AHEAD_S = 0.5  # how much speech is sent ahead of real time


class RemoteAudioInput(AudioInput):
    """PCM16 mono 16 kHz pushed by the server; consumed by one push-to-talk capture at a time."""

    name = "remote-mic"

    def __init__(self) -> None:
        self._queue: asyncio.Queue[bytes | None] | None = None

    def open(self) -> None:
        """Call on ``ptt.start``, before any audio frame, so early frames are not lost."""
        self._queue = asyncio.Queue(2000)

    def feed(self, data: bytes) -> bool:
        if self._queue is None:
            return False
        if len(data) >= 2 and not self._queue.full():
            self._queue.put_nowait(data[: len(data) // 2 * 2])
        return True

    def close(self) -> None:
        if self._queue is not None and not self._queue.full():
            self._queue.put_nowait(None)

    async def capture(self, stop: asyncio.Event) -> AsyncIterator[AudioChunk]:
        queue = self._queue
        if queue is None:
            return
        loop = asyncio.get_running_loop()
        last = loop.time()
        try:
            while not (stop.is_set() and queue.empty()):
                try:
                    data = await asyncio.wait_for(queue.get(), 0.05)
                except TimeoutError:
                    if loop.time() - last > _IDLE_TIMEOUT_S:
                        break
                    continue
                if data is None:
                    break
                last = loop.time()
                yield AudioChunk(data, MIC_RATE)
        finally:
            if self._queue is queue:
                self._queue = None


class RemoteAudioOutput(AudioOutput):
    """Streams speech to the client, paced at real time so cancel stops it quickly.

    ``send`` takes either a ``(type, payload)`` control message or raw PCM bytes; both keep order.
    """

    name = "remote-speaker"

    def __init__(self, send: Callable[[tuple[str, dict[str, Any]] | bytes], None]) -> None:
        self._send = send
        self._rate = 0  # 0 = no stream open
        self._until = 0.0  # loop time at which everything sent has been heard
        self._levels: list[asyncio.TimerHandle] = []
        self.closed = False

    async def play(self, chunk: AudioChunk, on_level: LevelCallback) -> None:
        if self.closed:
            return
        loop = asyncio.get_running_loop()
        if self._rate != chunk.sample_rate:
            self._rate = chunk.sample_rate
            self._send(("audio.start", {"format": "pcm_s16le", "rate": chunk.sample_rate, "channels": 1}))
        step = int(chunk.sample_rate * _FRAME_S) * 2
        for i in range(0, len(chunk.pcm), step):
            frame = AudioChunk(chunk.pcm[i : i + step], chunk.sample_rate)
            while self._until - loop.time() > _AHEAD_S:
                await asyncio.sleep(0.02)
            if self.closed:
                return
            start = max(self._until, loop.time())
            self._send(frame.pcm)
            self._until = start + frame.duration
            samples = frame.samples()
            per = max(1, chunk.sample_rate // LEVEL_HZ)
            self._levels = [h for h in self._levels if h.when() > loop.time()]
            for k in range(0, len(samples), per):
                self._levels.append(loop.call_at(start + k / chunk.sample_rate, on_level, rms(samples[k : k + per])))

    async def drain(self) -> None:
        loop = asyncio.get_running_loop()
        await asyncio.sleep(max(0.0, self._until - loop.time()))
        self._end(False)

    def abort(self) -> None:
        for handle in self._levels:
            handle.cancel()
        self._end(True)

    def _end(self, cancelled: bool) -> None:
        self._levels = []
        self._until = 0.0
        if self._rate:
            self._rate = 0
            if not self.closed:
                self._send(("audio.end", {"cancelled": cancelled}))
