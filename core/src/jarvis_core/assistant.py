"""The dialogue manager: drives the state machine and the audio/LLM pipeline for each turn.

One turn = one asyncio task. New input pre-empts (cancels) the running turn, so at most one turn
is ever active and events from different turns never interleave.

Voice turn:  capture --(chunks)--> STT stream --> transcript.final --> reply
Reply:       LLM stream --deltas--> SentenceChunker --sentences--> TTS --chunks--> audio out
             (TTS starts on the first sentence while the LLM is still generating)
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from . import __version__
from .audio import LEVEL_HZ, AudioChunk, rms
from .backends import Engines
from .chunker import SentenceChunker, speakable
from .config import Config
from .events import EventHub
from .history import History
from .interfaces import AudioError, AudioInput, AudioOutput, ChatMessage, EngineError
from .protocol import PROTOCOL_VERSION, ErrorCode, IdGenerator, Message
from .state import State, StateMachine, Transition, Trigger

log = logging.getLogger(__name__)


@dataclass(frozen=True, eq=False)
class ClientAudio:
    """The microphone and speaker of a connected client that streams audio."""

    input: AudioInput
    output: AudioOutput


@dataclass
class Turn:
    id: str
    stop_capture: asyncio.Event = field(default_factory=asyncio.Event)
    speak: bool = True  # False for a remote client without audio: nothing is spoken anywhere
    client: ClientAudio | None = None  # whose mic/speaker this turn uses; None = this PC's


class Assistant:
    def __init__(self, cfg: Config, engines: Engines, hub: EventHub):
        self.cfg = cfg
        self.engines = engines
        self.hub = hub
        self.sm = StateMachine()
        self.sm.add_listener(self._on_transition)
        self._turn_ids = IdGenerator("t")
        self._turn: Turn | None = None
        self._task: asyncio.Task[None] | None = None
        self._recover_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self.history = History(cfg.history_token_budget, cfg.history_turns)
        self._system_prompt = cfg.resolved_system_prompt()
        self._level_last: dict[str, float] = {}
        self._stt_ready = False
        self._stt_loading: asyncio.Future[None] | None = None

    # ------------------------------------------------------------------ lifecycle / info

    @property
    def state(self) -> State:
        return self.sm.state

    def capabilities(self) -> list[str]:
        caps = ["text_input", "ptt", "stt", "audio_level", "audio_stream", "cancel"]
        if self.engines.tts is not None:
            caps.insert(3, "tts")
        if self.cfg.demo:
            caps.append("demo")
        return caps

    def hello_payload(self, *, text_only: bool = False) -> dict[str, Any]:
        """``text_only``: for a remote client that cannot use voice (e.g. the phone browser)."""
        caps = self.capabilities()
        if text_only:
            caps = [c for c in caps if c in ("text_input", "cancel", "demo")]
        return {
            "protocol_version": PROTOCOL_VERSION,
            "capabilities": caps,
            "server": {"name": "jarvis-core", "version": __version__},
            "backends": self.engines.names(),
        }

    def snapshot_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"state": self.state.value}
        if self.state is not State.IDLE and self._turn:
            payload["turn_id"] = self._turn.id
        return payload

    async def start(self) -> None:
        stt = self.engines.stt
        for engine in self.engines.all():
            if engine is stt and not self.engines.audio_in.available():
                # No microphone: don't spend RAM on a speech model nobody can use yet.
                log.info("no audio input available: %s STT will load on first push-to-talk", stt.name)
                continue
            await engine.start()
            if engine is stt:
                self._stt_ready = True

    async def check_backends(self) -> None:
        """Startup diagnostics + prompt warm-up, in the background once the server is listening
        (a refused localhost connect takes ~2 s on Windows, which must not delay the UI)."""
        llm = self.engines.llm
        if not await llm.health():
            log.warning(
                "LLM backend %r is not reachable right now (%s). The core will keep running; "
                "turns will report llm_unavailable until it is up.",
                llm.name, getattr(llm, "base_url", "?"),
            )
            return
        warmup = getattr(llm, "warmup", None)
        if warmup is None:
            return
        t0 = asyncio.get_running_loop().time()
        try:
            # System prompt + a dummy message: caches the persona prefix so turn 1 is fast too.
            await warmup([{"role": "system", "content": self._system_prompt}, {"role": "user", "content": "Hi"}])
            log.info("LLM warm-up done in %.1f s (persona prompt cached)", asyncio.get_running_loop().time() - t0)
        except Exception as e:  # best effort
            log.warning("LLM warm-up failed: %s", e)

    async def aclose(self) -> None:
        await self._preempt()
        for engine in self.engines.all():
            try:
                await engine.aclose()
            except Exception:
                log.exception("error closing %s", engine.name)

    # ------------------------------------------------------------------ inputs (ui -> core)

    async def handle(self, msg: Message, *, remote: bool = False, client: ClientAudio | None = None) -> None:
        """Dispatch a validated ui->core message (``hello`` is handled by the server)."""
        async with self._lock:
            match msg.type:
                case "user.text":
                    await self._start_text_turn(msg.payload["text"].strip(), speak=client is not None or not remote,
                                                client=client)
                case "ptt.start":
                    await self._start_voice_turn(client)
                case "ptt.stop":
                    self._ptt_stop(client)
                case "cancel":
                    await self._cancel()
                case _:
                    log.debug("ignoring %s", msg.type)

    # convenience wrappers (used by tests and the CLI)
    async def submit_text(self, text: str) -> None:
        async with self._lock:
            await self._start_text_turn(text.strip())

    async def ptt_start(self) -> None:
        async with self._lock:
            await self._start_voice_turn()

    async def ptt_stop(self) -> None:
        async with self._lock:
            self._ptt_stop()

    async def cancel(self) -> None:
        async with self._lock:
            await self._cancel()

    async def wait_turn(self) -> None:
        """Wait until the current turn task (if any) finishes. For tests/CLI."""
        while self._task is not None and not self._task.done():
            await asyncio.wait({self._task})

    # ------------------------------------------------------------------ turn control

    def _new_turn(self, speak: bool = True, client: ClientAudio | None = None) -> Turn:
        self._turn = Turn(self._turn_ids(), speak=speak, client=client)
        return self._turn

    async def _preempt(self) -> None:
        """Cancel the running turn and any pending error-recovery timer."""
        for task in (self._recover_task, self._task):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.wait({task})
        self._recover_task = None
        self._task = None

    def _spawn(self, turn: Turn, work: Callable[[], Awaitable[None]]) -> None:
        self._task = asyncio.create_task(self._guard(turn, work), name=f"turn-{turn.id}")

    async def _start_text_turn(self, text: str, speak: bool = True, client: ClientAudio | None = None) -> None:
        if not text:
            return
        await self._preempt()
        turn = self._new_turn(speak, client)
        self.sm.fire(Trigger.USER_TEXT, turn.id)
        self._spawn(turn, lambda: self._reply(turn, text))

    async def _start_voice_turn(self, client: ClientAudio | None = None) -> None:
        if self.state is State.LISTENING:
            return  # already capturing (e.g. key auto-repeat)
        await self._preempt()
        turn = self._new_turn(client=client)
        self.sm.fire(Trigger.PTT_START, turn.id)
        self._spawn(turn, lambda: self._voice(turn))

    def _ptt_stop(self, client: ClientAudio | None = None) -> None:
        if self.state is not State.LISTENING or self._turn is None or self._turn.client is not client:
            return  # capture already ended on its own, or someone else's button; harmless
        self._turn.stop_capture.set()
        self.sm.fire(Trigger.PTT_STOP, self._turn.id)  # immediate UI feedback

    async def _cancel(self) -> None:
        await self._preempt()
        self.sm.try_fire(Trigger.CANCEL, self._turn.id if self._turn else None)

    async def _guard(self, turn: Turn, work: Callable[[], Awaitable[None]]) -> None:
        try:
            await work()
        except asyncio.CancelledError:
            raise
        except EngineError as e:
            log.warning("turn %s failed: %s", turn.id, e)
            self._fail(turn, e.code, str(e))
        except Exception as e:
            log.exception("turn %s crashed", turn.id)
            self._fail(turn, ErrorCode.INTERNAL, f"Internal error: {e!r}")

    def _fail(self, turn: Turn, code: str, message: str) -> None:
        self.hub.emit("error", {"code": str(code), "message": message, "turn_id": turn.id})
        if self.sm.try_fire(Trigger.FAIL, turn.id):
            self._recover_task = asyncio.create_task(self._recover_later(turn))

    async def _recover_later(self, turn: Turn) -> None:
        await asyncio.sleep(self.cfg.error_hold_seconds)
        self.sm.try_fire(Trigger.RECOVER, turn.id)

    # ------------------------------------------------------------------ voice capture

    async def _voice(self, turn: Turn) -> None:
        audio_in = turn.client.input if turn.client else self.engines.audio_in
        if not self._stt_ready:
            if not audio_in.available():
                raise AudioError("No microphone available. Connect one, or set [audio] input = "
                                 "\"wav:<file>\" to test voice input.")
            if self._stt_loading is None:
                log.info("loading %s STT on first use...", self.engines.stt.name)
                self._stt_loading = asyncio.ensure_future(self.engines.stt.start())
            try:
                await asyncio.shield(self._stt_loading)  # a cancelled turn must not load it twice
            except Exception:
                self._stt_loading = None
                raise
            self._stt_ready = True
        stream = self.engines.stt.create_stream()
        captured = 0.0
        try:
            async for chunk in audio_in.capture(turn.stop_capture):
                self._level("mic", rms(chunk.samples()))
                captured += chunk.duration
                partial = await stream.accept(chunk)
                if partial is not None and not turn.stop_capture.is_set():
                    self.hub.emit("transcript.partial", {"text": partial, "turn_id": turn.id})
                if captured >= self.cfg.max_listen_seconds:
                    log.info("max listen time reached (%.0fs)", captured)
                    break
        finally:
            self._level_final("mic")
        if self.state is State.LISTENING:  # capture ended by itself (EOF / max time)
            self.sm.fire(Trigger.PTT_STOP, turn.id)
        text = (await stream.finalize()).strip()
        self.hub.emit("transcript.final", {"text": text, "turn_id": turn.id})
        if not text:
            self.sm.fire(Trigger.TURN_COMPLETE, turn.id)
            return
        await self._reply(turn, text)

    # ------------------------------------------------------------------ reply

    def _messages_for(self, user_text: str) -> list[ChatMessage]:
        msgs: list[ChatMessage] = [{"role": "system", "content": self._system_prompt}]
        msgs.extend(self.history.messages())
        if self.cfg.inject_time:
            # The note stays in the stored history too (see _reply), so next turn's prompt starts
            # with exactly the same text and llama-server only evaluates the new message.
            user_text = f"[Local time: {datetime.now():%A %d %B %Y, %H:%M}]\n{user_text}"
        msgs.append({"role": "user", "content": user_text})
        return msgs

    def _remember(self, user_text: str, reply: str) -> None:
        self.history.add(user_text, reply)

    async def _reply(self, turn: Turn, user_text: str) -> None:
        tts = self.engines.tts if turn.speak else None
        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        speaker = asyncio.create_task(self._speak(turn, sentences)) if tts else None
        # Short first chunk => speech starts after a few tokens (see SentenceChunker).
        chunker = SentenceChunker(first_min_chars=4, first_soft_chars=24)
        parts: list[str] = []
        finish = "stop"
        done_sent = False
        try:
            messages = self._messages_for(user_text)
            user_text = messages[-1]["content"]  # remember exactly what was sent (prefix cache)
            async for chunk in self.engines.llm.stream_chat(messages):
                if speaker is not None and speaker.done():
                    await speaker  # TTS/playback failed: surface its exception now
                if chunk.text:
                    parts.append(chunk.text)
                    self.hub.emit("assistant.delta", {"text": chunk.text, "turn_id": turn.id})
                    if speaker is not None:
                        for s in chunker.feed(chunk.text):
                            sentences.put_nowait(s)
                if chunk.finish_reason:
                    finish = chunk.finish_reason if chunk.finish_reason in ("stop", "length") else "stop"
            text = "".join(parts)
            if not text.strip():
                log.warning(
                    "LLM returned no visible text (finish_reason=%s). With a reasoning model keep "
                    "--reasoning off, or raise --max-tokens.", finish,
                )
            self._remember(user_text, text)
            self.hub.emit("assistant.done", {"text": text, "turn_id": turn.id, "finish_reason": finish})
            done_sent = True
            if speaker is not None:
                for s in chunker.flush():
                    sentences.put_nowait(s)
                sentences.put_nowait(None)
                await speaker
            self.sm.fire(Trigger.TURN_COMPLETE, turn.id)
        except BaseException as e:
            if speaker is not None and not speaker.done():
                speaker.cancel()
                await asyncio.wait({speaker})
            if not done_sent and parts:
                partial = "".join(parts)
                self._remember(user_text, partial)
                reason = "cancelled" if isinstance(e, asyncio.CancelledError) else "error"
                self.hub.emit("assistant.done", {"text": partial, "turn_id": turn.id, "finish_reason": reason})
            raise

    async def _speak(self, turn: Turn, sentences: asyncio.Queue[str | None]) -> None:
        """Synthesise ahead while playing: a producer turns sentences into audio (bounded queue)
        and this coroutine plays it, so sentence N+1 is synthesised during sentence N."""
        tts, out = self.engines.tts, turn.client.output if turn.client else self.engines.audio_out
        assert tts is not None
        audio: asyncio.Queue[AudioChunk | BaseException | None] = asyncio.Queue(maxsize=8)

        async def produce() -> None:
            try:
                while (sentence := await sentences.get()) is not None:
                    text = speakable(sentence)
                    if text:
                        async for chunk in tts.synthesize(text):
                            await audio.put(chunk)
                await audio.put(None)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # hand the failure to the player, which re-raises it
                await audio.put(e)

        producer = asyncio.create_task(produce(), name=f"tts-{turn.id}")
        try:
            while (item := await audio.get()) is not None:
                if isinstance(item, BaseException):
                    raise item
                if self.state is State.THINKING:
                    self.sm.fire(Trigger.SPEECH_START, turn.id)
                await out.play(item, lambda r: self._level("tts", r))
            await out.drain()
        except BaseException:
            out.abort()
            raise
        finally:
            if not producer.done():
                producer.cancel()
                await asyncio.wait({producer})
            self._level_final("tts")

    # ------------------------------------------------------------------ events

    def _on_transition(self, tr: Transition) -> None:
        payload: dict[str, Any] = {"state": tr.state.value, "previous": tr.previous.value}
        if tr.turn_id:
            payload["turn_id"] = tr.turn_id
        self.hub.emit("state.changed", payload)

    def _level(self, source: str, value: float) -> None:
        now = asyncio.get_running_loop().time()
        if now - self._level_last.get(source, -1.0) < 0.8 / LEVEL_HZ:
            return  # throttle to ~30 Hz
        self._level_last[source] = now
        self.hub.emit("audio.level", {"source": source, "rms": round(value, 4)})

    def _level_final(self, source: str) -> None:
        if self._level_last.pop(source, None) is not None:
            self.hub.emit("audio.level", {"source": source, "rms": 0.0})
