"""Engine implementations and the factory that picks them from :class:`~jarvis_core.config.Config`.

To add an engine (e.g. sherpa-onnx STT, Kokoro TTS): implement the interface from
:mod:`jarvis_core.interfaces` in a new module here, then add a branch below. Import heavy
dependencies lazily inside that branch so unused engines cost no RAM.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import Config
from ..interfaces import AudioInput, AudioOutput, LLMBackend, STTEngine, TTSEngine


@dataclass
class Engines:
    llm: LLMBackend
    stt: STTEngine
    tts: TTSEngine | None
    audio_in: AudioInput
    audio_out: AudioOutput

    def all(self):
        return [e for e in (self.llm, self.stt, self.tts, self.audio_in, self.audio_out) if e is not None]

    def names(self) -> dict[str, str]:
        return {
            "llm": self.llm.name,
            "stt": self.stt.name,
            "tts": self.tts.name if self.tts else "none",
            "audio_in": self.audio_in.name,
            "audio_out": self.audio_out.name,
        }


_VOICE_HINT = (
    "the real speech/audio engines need the 'voice' extra: "
    'core\\.venv\\Scripts\\python -m pip install -e "core[voice]"'
)


def _voice_import(module: str):
    """Import a voice-engine module, turning a missing dependency into a clear config error."""
    import importlib

    try:
        return importlib.import_module(f"{__name__}.{module}")
    except ImportError as e:
        raise ValueError(f"{_VOICE_HINT} ({e})") from None


def build_engines(cfg: Config) -> Engines:
    from . import mock

    speed = cfg.mock_speed

    if cfg.llm == "mock":
        llm: LLMBackend = mock.MockLLM(speed=speed)
    elif cfg.llm == "openai":
        from .openai_compat import OpenAICompatLLM

        llm = OpenAICompatLLM(
            base_url=cfg.llm_url,
            model=cfg.llm_model,
            api_key=cfg.llm_api_key,
            temperature=cfg.llm_temperature,
            max_tokens=cfg.llm_max_tokens,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}} if cfg.llm_reasoning == "off" else None,
        )
    else:
        raise ValueError(f"unknown llm backend {cfg.llm!r} (expected: openai, mock)")

    if cfg.stt == "mock":
        stt: STTEngine = mock.MockSTT(script=cfg.stt_mock_script)
    elif cfg.stt == "parakeet":
        stt = _voice_import("sherpa").ParakeetSTT(cfg.stt_model_dir, cfg.vad_model, cfg.stt_threads)
    else:
        raise ValueError(f"unknown stt engine {cfg.stt!r} (expected: mock, parakeet)")

    if cfg.tts == "mock":
        tts: TTSEngine | None = mock.MockTTS(speed=speed)
    elif cfg.tts == "kokoro":
        tts = _voice_import("sherpa").KokoroTTS(cfg.tts_model_dir, cfg.tts_voice, cfg.tts_speed, cfg.tts_threads)
    elif cfg.tts == "none":
        tts = None
    else:
        raise ValueError(f"unknown tts engine {cfg.tts!r} (expected: mock, kokoro, none)")

    if cfg.audio_in == "mock":
        audio_in: AudioInput = mock.MockAudioInput(speed=speed, max_seconds=cfg.max_listen_seconds)
    elif cfg.audio_in.startswith("wav:"):
        # Dev path: a WAV file stands in for the microphone (real-time paced, ends at EOF).
        audio_in = mock.WavAudioInput(cfg.audio_in[4:], speed=speed)
    elif cfg.audio_in == "default" or cfg.audio_in.startswith("device:"):
        audio_in = _voice_import("sounddev").SoundDeviceInput(cfg.audio_in)
    else:
        raise ValueError(f"unknown audio input {cfg.audio_in!r} (expected: mock, default, device:<x>, wav:<path>)")

    if cfg.audio_out == "mock":
        audio_out: AudioOutput = mock.MockAudioOutput(speed=speed)
    elif cfg.audio_out == "default" or cfg.audio_out.startswith("device:"):
        audio_out = _voice_import("sounddev").SoundDeviceOutput(cfg.audio_out)
    else:
        raise ValueError(f"unknown audio output {cfg.audio_out!r} (expected: mock, default, device:<x>)")

    return Engines(llm, stt, tts, audio_in, audio_out)
