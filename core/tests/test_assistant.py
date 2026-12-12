"""End-to-end pipeline tests with mock engines (time-compressed)."""

import asyncio
import struct
import wave

import pytest

from jarvis_core.backends import build_engines
from jarvis_core.backends.mock import MockLLM
from jarvis_core.interfaces import TTSEngine, TTSError
from jarvis_core.state import State

from .conftest import fast_config


async def wait_for_state(a, state, timeout=5.0):
    async def poll():
        while a.state is not state:
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout)


async def test_text_turn_full_sequence(make_assistant):
    a, rec = await make_assistant()
    await a.submit_text("Hello")
    await a.wait_turn()

    assert a.state is State.IDLE
    assert rec.states() == ["thinking", "speaking", "idle"]
    deltas = rec.of("assistant.delta")
    done = rec.of("assistant.done")
    assert len(deltas) > 5 and len(done) == 1
    assert "".join(d.payload["text"] for d in deltas) == done[0].payload["text"]
    assert done[0].payload["finish_reason"] == "stop"
    assert 'You said: "Hello".' in done[0].payload["text"]
    # every turn-scoped event carries the same turn id
    turn_ids = {m.payload.get("turn_id") for m in rec.events if m.type != "audio.level"}
    assert turn_ids == {"t-1"}
    # TTS levels were reported and the final one is silence
    levels = [m for m in rec.of("audio.level") if m.payload["source"] == "tts"]
    assert levels and levels[-1].payload["rms"] == 0.0
    assert max(m.payload["rms"] for m in levels) > 0.01
    # state.changed carries previous
    sc = rec.of("state.changed")
    assert [m.payload["previous"] for m in sc] == ["idle", "thinking", "speaking"]


async def test_text_turn_without_tts(make_assistant):
    a, rec = await make_assistant(tts="none")
    assert "tts" not in a.capabilities()
    await a.submit_text("Hello")
    await a.wait_turn()
    assert rec.states() == ["thinking", "idle"]
    assert not rec.of("audio.level")


async def test_history_is_kept_and_bounded(make_assistant):
    a, _ = await make_assistant(history_turns=2)
    for i in range(4):
        await a.submit_text(f"message {i}")
        await a.wait_turn()
    msgs = a._messages_for("next")
    assert msgs[0]["role"] == "system" and "JARVIS" in msgs[0]["content"]
    assert [m["role"] for m in msgs[1:]] == ["user", "assistant", "user", "assistant", "user"]
    # history keeps the exact text sent (time note included) so the prompt prefix is cacheable
    assert msgs[1]["content"].startswith("[Local time: ") and msgs[1]["content"].endswith("\nmessage 2")
    assert msgs[-1]["content"].startswith("[Local time: ") and msgs[-1]["content"].endswith("\nnext")


async def test_time_injection_can_be_disabled(make_assistant):
    a, _ = await make_assistant(inject_time=False, user_title="sir")
    msgs = a._messages_for("hi")
    assert msgs[-1]["content"] == "hi"
    assert '"sir"' in msgs[0]["content"]


async def test_voice_turn_with_mock_mic(make_assistant):
    a, rec = await make_assistant(mock_speed=20.0)
    await a.ptt_start()
    assert a.state is State.LISTENING
    await asyncio.sleep(2.0 / 20)  # "hold" the button for 2 s of audio
    await a.ptt_stop()
    assert a.state is State.THINKING  # immediate feedback on release
    await a.wait_turn()

    assert rec.states() == ["listening", "thinking", "speaking", "idle"]
    assert rec.of("transcript.partial"), "expected partial transcripts while listening"
    final = rec.of("transcript.final")
    assert [m.payload["text"] for m in final] == ["What's the weather like today?"]
    mic = [m for m in rec.of("audio.level") if m.payload["source"] == "mic"]
    assert mic and mic[-1].payload["rms"] == 0.0
    assert "weather" in rec.of("assistant.done")[0].payload["text"]
    # ordering: transcript.final comes after entering thinking and before any reply text
    types = rec.types()
    assert types.index("transcript.final") < types.index("assistant.delta")


async def test_very_short_press_hears_nothing(make_assistant):
    a, rec = await make_assistant(mock_speed=1.0)
    await a.ptt_start()
    await a.ptt_stop()
    await a.wait_turn()
    assert rec.of("transcript.final")[0].payload["text"] == ""
    assert rec.states() == ["listening", "thinking", "idle"]
    assert not rec.of("assistant.delta")


async def test_wav_input_ends_capture_by_itself(make_assistant, tmp_path):
    path = tmp_path / "speech.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(struct.pack("<hh", 3000, -3000) * 16000)  # 1 s stereo
    a, rec = await make_assistant(audio_in=f"wav:{path}")
    await a.ptt_start()
    await a.wait_turn()  # no ptt.stop needed: EOF ends capture
    await a.ptt_stop()  # late release is a harmless no-op
    assert rec.states() == ["listening", "thinking", "speaking", "idle"]
    assert not rec.of("error")


async def test_missing_wav_fails_at_start():
    cfg = fast_config(audio_in="wav:does-not-exist.wav")
    eng = build_engines(cfg)
    with pytest.raises(Exception, match="not found"):
        await eng.audio_in.start()


async def test_cancel_while_speaking(make_assistant):
    a, rec = await make_assistant(mock_speed=5.0)
    await a.submit_text("/long")
    await wait_for_state(a, State.SPEAKING)
    await a.cancel()
    assert a.state is State.IDLE
    assert rec.states()[-1] == "idle"
    assert rec.of("audio.level")[-1].payload["rms"] == 0.0
    # the LLM was still streaming at speed 5, so the reply is reported as cancelled
    done = rec.of("assistant.done")
    assert len(done) == 1 and done[0].payload["finish_reason"] in ("cancelled", "stop")
    n = len(rec.events)
    await asyncio.sleep(0.2)
    assert len(rec.events) == n, "no events may arrive after cancel"


async def test_cancel_while_thinking_before_any_text(make_assistant):
    a, rec = await make_assistant(mock_speed=1.0)  # 0.6 s before first token
    await a.submit_text("Hello")
    await asyncio.sleep(0.05)
    await a.cancel()
    assert rec.states() == ["thinking", "idle"]
    assert not rec.of("assistant.done")  # nothing was said yet
    assert len(a.history) == 0


async def test_cancel_when_idle_is_noop(make_assistant):
    a, rec = await make_assistant()
    await a.cancel()
    await a.ptt_stop()
    assert rec.events == []


async def test_new_text_preempts_running_turn(make_assistant):
    a, rec = await make_assistant(mock_speed=5.0)
    await a.submit_text("/long")
    await wait_for_state(a, State.SPEAKING)
    await a.submit_text("second")
    await a.wait_turn()
    done = rec.of("assistant.done")
    assert done[0].payload["turn_id"] == "t-1"
    assert done[-1].payload["turn_id"] == "t-2" and done[-1].payload["finish_reason"] == "stop"
    # speaking -> thinking directly (pre-emption), no idle in between
    sc = [(m.payload["previous"], m.payload["state"]) for m in rec.of("state.changed")]
    assert ("speaking", "thinking") in sc
    # no t-1 events after t-2 started
    first_t2 = next(i for i, m in enumerate(rec.events) if m.payload.get("turn_id") == "t-2")
    assert all(m.payload.get("turn_id") != "t-1" for m in rec.events[first_t2:])


async def test_ptt_barge_in_while_speaking(make_assistant):
    a, rec = await make_assistant(mock_speed=5.0)
    await a.submit_text("/long")
    await wait_for_state(a, State.SPEAKING)
    await a.ptt_start()
    assert a.state is State.LISTENING
    await a.cancel()
    assert rec.states()[-2:] == ["listening", "idle"]


async def test_llm_error_goes_to_error_then_idle(make_assistant):
    a, rec = await make_assistant()
    await a.submit_text("/error")
    await a.wait_turn()
    err = rec.of("error")
    assert len(err) == 1 and err[0].payload["code"] == "llm_error" and err[0].payload["turn_id"] == "t-1"
    assert a.state is State.ERROR
    await wait_for_state(a, State.IDLE)
    assert rec.states() == ["thinking", "error", "idle"]


async def test_input_during_error_state_starts_new_turn(make_assistant):
    a, rec = await make_assistant(error_hold_seconds=10)
    await a.submit_text("/error")
    await a.wait_turn()
    assert a.state is State.ERROR
    await a.submit_text("hello again")
    await a.wait_turn()
    assert rec.states() == ["thinking", "error", "thinking", "speaking", "idle"]


async def test_llm_unavailable_degrades_gracefully(make_assistant):
    cfg = fast_config(llm="openai", llm_url="http://127.0.0.1:9/v1")  # nothing listens on port 9
    a, rec = await make_assistant(engines=build_engines(cfg))
    await a.submit_text("Hello")
    await a.wait_turn()
    err = rec.of("error")
    assert err and err[0].payload["code"] == "llm_unavailable"
    assert "llama-server" in err[0].payload["message"]
    await wait_for_state(a, State.IDLE)
    await a.aclose()


class BrokenTTS(TTSEngine):
    name = "broken"

    async def synthesize(self, text):
        raise TTSError("speaker on fire")
        yield  # pragma: no cover


async def test_tts_failure_reports_tts_error(make_assistant):
    cfg = fast_config()
    eng = build_engines(cfg)
    eng.tts = BrokenTTS()
    a, rec = await make_assistant(engines=eng)
    await a.submit_text("/long")
    await a.wait_turn()
    codes = [m.payload["code"] for m in rec.of("error")]
    assert codes == ["tts_error"]
    await wait_for_state(a, State.IDLE)


async def test_unexpected_exception_is_internal_error(make_assistant):
    class CrashLLM(MockLLM):
        async def stream_chat(self, messages):
            raise RuntimeError("boom")
            yield  # pragma: no cover

    cfg = fast_config()
    eng = build_engines(cfg)
    eng.llm = CrashLLM()
    a, rec = await make_assistant(engines=eng)
    await a.submit_text("hi")
    await a.wait_turn()
    assert rec.of("error")[0].payload["code"] == "internal"


async def test_hello_and_snapshot_payloads(make_assistant):
    a, _ = await make_assistant()
    h = a.hello_payload()
    assert h["protocol_version"] == "1.0"
    assert {"text_input", "ptt", "tts", "audio_level", "cancel", "demo"} <= set(h["capabilities"])
    assert h["backends"]["llm"] == "mock"
    assert a.snapshot_payload() == {"state": "idle"}


class SlowTTS(TTSEngine):
    """Takes 0.2 s to synthesise each sentence of 0.3 s audio (RTF ~0.67, like Kokoro fp32 here)."""

    name = "slow"

    async def synthesize(self, text):
        from jarvis_core.audio import synth_speechlike

        await asyncio.sleep(0.2)
        yield synth_speechlike(0.3, 16000)


async def test_tts_synthesises_ahead_of_playback(make_assistant):
    from jarvis_core.backends.mock import MockAudioOutput

    cfg = fast_config(mock_speed=1.0)
    eng = build_engines(cfg)
    eng.llm = MockLLM(speed=50)  # LLM finishes almost instantly
    eng.tts = SlowTTS()
    eng.audio_out = MockAudioOutput(speed=1.0)  # real-time playback
    a, rec = await make_assistant(engines=eng)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await a.submit_text("/long")  # 6 sentences -> 7 chunks with the short first chunk
    await a.wait_turn()
    elapsed = loop.time() - t0
    n = 7
    # Sequential synth+play would take n*(0.2+0.3)=3.5 s; overlapped ≈ 0.2 + n*0.3 = 2.3 s.
    assert elapsed < 0.2 + n * 0.3 + 0.6, elapsed
    assert rec.states()[-1] == "idle"


async def test_stt_loads_lazily_when_no_microphone(make_assistant):
    from jarvis_core.backends.mock import MockAudioInput, MockSTT

    starts = []

    class CountingSTT(MockSTT):
        async def start(self):
            starts.append(1)

    class NoMic(MockAudioInput):
        present = False

        def available(self):
            return self.present

    cfg = fast_config(mock_speed=20.0)
    eng = build_engines(cfg)
    eng.stt, eng.audio_in = CountingSTT(), NoMic(speed=20.0)
    a, rec = await make_assistant(engines=eng)
    assert starts == []  # not loaded at startup
    await a.ptt_start()
    await a.wait_turn()
    assert rec.of("error")[0].payload["code"] == "audio_error"
    assert starts == []
    eng.audio_in.present = True  # "mic plugged in"
    await wait_for_state(a, State.IDLE)
    await a.ptt_start()
    await asyncio.sleep(0.1)
    await a.ptt_stop()
    await a.wait_turn()
    assert starts == [1]  # loaded on first real use
    assert rec.of("transcript.final")[-1].payload["text"]


async def test_prompt_prefix_is_stable_across_turns(make_assistant):
    """Turn N+1's prompt must start with turn N's prompt + reply, byte for byte (prefix cache)."""
    seen = []

    class RecordingLLM(MockLLM):
        async def stream_chat(self, messages):
            seen.append([dict(m) for m in messages])
            async for c in super().stream_chat(messages):
                yield c

    cfg = fast_config()
    eng = build_engines(cfg)
    eng.llm = RecordingLLM(speed=200)
    a, rec = await make_assistant(engines=eng)
    for text in ("first", "second"):
        await a.submit_text(text)
        await a.wait_turn()
    first, second = seen
    reply = rec.of("assistant.done")[0].payload["text"]
    assert second[: len(first)] == first
    assert second[len(first)] == {"role": "assistant", "content": reply}
