"""Real microphone / speaker I/O via ``sounddevice`` (PortAudio). Requires the ``voice`` extra.

Device spec (config ``[audio] input/output``):
  ``default``                the Windows default device
  ``device:<index>``         a PortAudio device index (see ``python -m sounddevice``)
  ``device:<name part>``     first device whose name contains the text (case-insensitive)
"""

from __future__ import annotations

import asyncio
import collections
import logging
import threading
from collections.abc import AsyncIterator

import numpy as np
import sounddevice as sd

from ..audio import LEVEL_HZ, AudioChunk
from ..interfaces import AudioError, AudioInput, AudioOutput, LevelCallback

log = logging.getLogger(__name__)


def resolve_device(spec: str, kind: str) -> int | None:
    """``default`` -> None (PortAudio default); ``device:x`` -> index. Raises AudioError."""
    if spec == "default":
        return None
    if not spec.startswith("device:"):
        raise AudioError(f"bad {kind} device spec {spec!r} (use default or device:<name|index>)")
    want = spec[len("device:"):].strip()
    channels_key = "max_input_channels" if kind == "input" else "max_output_channels"
    devices = sd.query_devices()
    if want.isdigit():
        idx = int(want)
        if idx >= len(devices) or devices[idx][channels_key] < 1:
            raise AudioError(f"device {idx} is not an {kind} device")
        return idx
    for i, d in enumerate(devices):
        if want.lower() in d["name"].lower() and d[channels_key] > 0:
            return i
    raise AudioError(f"no {kind} device matching {want!r}")


def describe_default(kind: str) -> str | None:
    try:
        return sd.query_devices(kind=kind)["name"]
    except Exception:
        return None


class SoundDeviceInput(AudioInput):
    """Push-to-talk capture from a real microphone: 16 kHz mono int16, ~33 ms blocks."""

    SAMPLE_RATE = 16_000

    def __init__(self, spec: str = "default"):
        self.spec = spec
        self.name = "mic" if spec == "default" else f"mic({spec[7:]})"

    def available(self) -> bool:
        if self.spec == "default":
            return describe_default("input") is not None
        try:
            resolve_device(self.spec, "input")
            return True
        except AudioError:
            return False

    async def start(self) -> None:
        if self.spec == "default" and describe_default("input") is None:
            # Not fatal: the core runs fine without a mic; PTT turns report audio_error.
            log.warning("no microphone found; push-to-talk will report audio_error until one is connected "
                        "(use [audio] input = \"wav:<file>\" to test voice input)")

    async def capture(self, stop: asyncio.Event) -> AsyncIterator[AudioChunk]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes] = asyncio.Queue()

        def callback(indata, frames, time_info, status):  # PortAudio thread
            if status:
                log.debug("input status: %s", status)
            loop.call_soon_threadsafe(queue.put_nowait, bytes(indata))

        try:
            device = resolve_device(self.spec, "input")
            stream = sd.RawInputStream(
                samplerate=self.SAMPLE_RATE, channels=1, dtype="int16", device=device,
                blocksize=self.SAMPLE_RATE // LEVEL_HZ, callback=callback,
            )
            stream.start()
        except (sd.PortAudioError, ValueError) as e:
            raise AudioError(f"No microphone available ({e}). Connect one, or set [audio] input = "
                             "\"wav:<file>\" to test voice input.") from e
        try:
            while not stop.is_set():
                try:
                    data = await asyncio.wait_for(queue.get(), timeout=0.1)
                except TimeoutError:
                    continue
                yield AudioChunk(data, self.SAMPLE_RATE)
        finally:
            stream.abort()
            stream.close()


class SoundDeviceOutput(AudioOutput):
    """Speaker playback through a PortAudio *callback* stream fed from a small buffer.

    * ``play`` appends samples and returns once less than ``AHEAD_SECONDS`` is still queued, so
      the pipeline runs at real time and a cancel never has much to throw away.
    * Levels are computed from the samples the device actually consumed, delayed by the stream's
      output latency, so the orb pulses with what is audible.
    * ``abort`` (cancel) clears the buffer under a lock; no thread is ever blocked in a write.
    """

    AHEAD_SECONDS = 0.4

    def __init__(self, spec: str = "default"):
        self.spec = spec
        self.name = "speaker" if spec == "default" else f"speaker({spec[7:]})"
        self._stream: sd.RawOutputStream | None = None
        self._rate = 0
        self._lock = threading.Lock()
        self._buf: collections.deque[np.ndarray] = collections.deque()
        self._queued = 0  # samples in _buf
        self._on_level: LevelCallback | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending: set[asyncio.TimerHandle] = set()
        self._latency = 0.1

    async def start(self) -> None:
        if self.spec == "default" and describe_default("output") is None:
            raise AudioError("no audio output device found")
        resolve_device(self.spec, "output")  # validate early

    # -- PortAudio thread ---------------------------------------------------------------
    def _callback(self, outdata, frames, time_info, status) -> None:
        out = np.frombuffer(outdata, dtype=np.int16)
        filled = 0
        with self._lock:
            while filled < frames and self._buf:
                head = self._buf[0]
                take = min(len(head), frames - filled)
                out[filled : filled + take] = head[:take]
                filled += take
                if take == len(head):
                    self._buf.popleft()
                else:
                    self._buf[0] = head[take:]
            self._queued -= filled
        out[filled:] = 0
        if filled and self._loop is not None:
            level = float(np.sqrt(np.mean((out[:filled].astype(np.float32) / 32768.0) ** 2)))
            dac, now = time_info.outputBufferDacTime, time_info.currentTime
            delay = dac - now if dac > 0 and now > 0 else self._latency  # MME reports zeros
            delay = min(max(0.0, delay), 0.5)
            self._loop.call_soon_threadsafe(self._schedule_level, min(1.0, level), delay)

    # -- event loop -----------------------------------------------------------------------
    def _schedule_level(self, level: float, delay: float) -> None:
        if self._on_level is None:
            return
        handle = self._loop.call_later(delay, self._fire_level, level)
        self._pending.add(handle)

    def _fire_level(self, level: float) -> None:
        self._pending = {h for h in self._pending if not h.cancelled() and h.when() > self._loop.time()}
        if self._on_level is not None:
            self._on_level(level)

    def _open(self, rate: int) -> None:
        if self._stream is not None and self._rate == rate:
            if not self._stream.active:
                self._stream.start()
            return
        self._close()
        try:
            self._stream = sd.RawOutputStream(
                samplerate=rate, channels=1, dtype="int16", device=resolve_device(self.spec, "output"),
                blocksize=rate // LEVEL_HZ, latency="low", callback=self._callback,
            )
            self._stream.start()
        except (sd.PortAudioError, ValueError) as e:
            self._stream = None
            raise AudioError(f"cannot open audio output: {e}") from e
        self._rate = rate
        self._latency = float(self._stream.latency)
        log.info("audio output: %s @ %d Hz, latency %.0f ms",
                 describe_default("output") if self.spec == "default" else self.spec, rate,
                 1000 * self._stream.latency)

    def _close(self) -> None:
        if self._stream is not None:
            try:
                self._stream.abort()
                self._stream.close()
            except sd.PortAudioError:
                pass
            self._stream = None

    async def play(self, chunk: AudioChunk, on_level: LevelCallback) -> None:
        self._loop = asyncio.get_running_loop()
        self._on_level = on_level
        if self._stream is None or self._rate != chunk.sample_rate or not self._stream.active:
            await asyncio.to_thread(self._open, chunk.sample_rate)
        samples = np.frombuffer(chunk.pcm, dtype=np.int16).copy()
        with self._lock:
            self._buf.append(samples)
            self._queued += len(samples)
        ahead = int(self.AHEAD_SECONDS * chunk.sample_rate)
        while self._queued > ahead:
            await asyncio.sleep(0.03)

    async def drain(self) -> None:
        if self._stream is None:
            return
        while self._queued > 0:
            await asyncio.sleep(0.02)
        await asyncio.sleep(float(self._stream.latency) + 0.05)  # let the device buffer play out
        await asyncio.to_thread(self._stream.stop)  # no audio callbacks while idle

    def abort(self) -> None:
        with self._lock:
            self._buf.clear()
            self._queued = 0
        for h in self._pending:
            h.cancel()
        self._pending.clear()
        self._on_level = None
        if self._stream is not None:
            try:
                self._stream.abort()
            except sd.PortAudioError:
                pass

    async def aclose(self) -> None:
        self.abort()
        self._close()
