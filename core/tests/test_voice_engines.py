"""Logic of the real voice engines, tested with fakes (no models, no audio hardware needed)."""

import asyncio
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("sherpa_onnx")
sd = pytest.importorskip("sounddevice")

from jarvis_core.audio import AudioChunk  # noqa: E402
from jarvis_core.backends import build_engines  # noqa: E402
from jarvis_core.backends.sherpa import KokoroTTS, ParakeetSTT, _ParakeetStream, resample_linear  # noqa: E402
from jarvis_core.backends.sounddev import SoundDeviceOutput  # noqa: E402
from jarvis_core.interfaces import STTError, TTSError  # noqa: E402

from .conftest import fast_config  # noqa: E402


def chunk(seconds: float, rate: int = 16000, amp: int = 3000) -> AudioChunk:
    return AudioChunk((np.full(int(seconds * rate), amp, dtype=np.int16)).tobytes(), rate)


def test_kokoro_voice_names_match_sherpa_speaker_ids():
    assert KokoroTTS._speaker_id("af_heart") == 3  # ids used by bench/reference/tts_kokoro.py
    assert KokoroTTS._speaker_id("bm_george") == 26
    assert KokoroTTS._speaker_id("7") == 7
    with pytest.raises(TTSError, match="unknown Kokoro voice"):
        KokoroTTS._speaker_id("hal9000")


async def test_kokoro_missing_model_dir_is_a_clear_error(tmp_path):
    tts = KokoroTTS(str(tmp_path / "nope"))
    with pytest.raises(TTSError, match="not found"):
        await tts.start()


async def test_parakeet_missing_model_dir_is_a_clear_error(tmp_path):
    with pytest.raises(STTError, match="not found"):
        await ParakeetSTT(str(tmp_path / "nope")).start()


def test_resample_linear():
    x = np.arange(48, dtype=np.float32)
    y = resample_linear(x, 48000, 16000)
    assert len(y) == 16 and y[0] == 0 and abs(y[-1] - 47) < 1e-4
    assert resample_linear(x, 16000, 16000) is x


class FakeEngine:
    def __init__(self, speech=True):
        self.speech = speech
        self.decodes = []

    def decode(self, audio, rate):
        self.decodes.append(len(audio) / rate)
        return f"words {len(audio) // rate}"

    def has_speech(self, audio, rate):
        return self.speech


async def test_parakeet_stream_partials_and_final():
    eng = FakeEngine()
    s = _ParakeetStream(eng)
    partials = []
    for _ in range(90):  # 3 s of audio in 33 ms chunks
        p = await s.accept(chunk(1 / 30))
        if p:
            partials.append(p)
        await asyncio.sleep(0.001)  # let background partial decodes finish
    assert partials and partials[0].startswith("words")
    assert await s.finalize() == "words 2"  # 89 full chunks ≈ 2.97 s
    assert eng.decodes[-1] == pytest.approx(3.0, abs=0.05)


async def test_parakeet_stream_vad_gate_and_short_audio():
    s = _ParakeetStream(FakeEngine(speech=False))
    await s.accept(chunk(1.0))
    assert await s.finalize() == ""  # VAD heard nothing: no hallucinated transcript
    s = _ParakeetStream(FakeEngine())
    await s.accept(chunk(0.1))
    assert await s.finalize() == ""  # too short to be speech


def test_factory_builds_real_engines_lazily(tmp_path):
    cfg = fast_config(stt="parakeet", tts="kokoro", audio_in="wav:x.wav", audio_out="default",
                      stt_model_dir=str(tmp_path), tts_model_dir=str(tmp_path))
    eng = build_engines(cfg)
    assert eng.names() == {"llm": "mock", "stt": "parakeet", "tts": "kokoro", "audio_in": "wav", "audio_out": "speaker"}
    with pytest.raises(ValueError, match="unknown audio input"):
        build_engines(fast_config(audio_in="mic-please"))


def _fake_time(dac=0.0, now=0.0):
    return SimpleNamespace(outputBufferDacTime=dac, currentTime=now)


async def test_speaker_callback_consumes_buffer_and_reports_levels():
    out = SoundDeviceOutput("default")
    out._loop = asyncio.get_running_loop()
    out._latency = 0.0
    levels = []
    out._on_level = levels.append
    samples = np.full(800, 16384, dtype=np.int16)  # half scale
    out._buf.append(samples.copy())
    out._queued = 800
    buf = bytearray(533 * 2)
    out._callback(buf, 533, _fake_time(), None)
    played = np.frombuffer(bytes(buf), dtype=np.int16)
    assert (played == 16384).all() and out._queued == 267
    buf = bytearray(533 * 2)
    out._callback(buf, 533, _fake_time(), None)
    played = np.frombuffer(bytes(buf), dtype=np.int16)
    assert (played[:267] == 16384).all() and (played[267:] == 0).all()  # underrun pads silence
    assert out._queued == 0
    await asyncio.sleep(0.05)  # > one Windows timer tick (15.6 ms)
    assert len(levels) == 2 and levels[0] == pytest.approx(0.5, abs=0.01)


async def test_speaker_abort_drops_buffered_audio_and_pending_levels():
    out = SoundDeviceOutput("default")
    out._loop = asyncio.get_running_loop()
    levels = []
    out._on_level = levels.append
    out._latency = 0.2
    out._buf.append(np.ones(10_000, dtype=np.int16))
    out._queued = 10_000
    out._callback(bytearray(533 * 2), 533, _fake_time(), None)
    await asyncio.sleep(0)  # level scheduled 0.2 s in the future
    out.abort()
    assert out._queued == 0 and not out._buf
    await asyncio.sleep(0.25)
    assert levels == []  # cancelled with the audio
