"""Core configuration.

Precedence (lowest → highest): built-in defaults < TOML file(s) < ``JARVIS_*`` env vars < CLI flags.
The TOML file is ``config/jarvis.toml`` at the repo root (shared with the launcher); an optional
``jarvis.local.toml`` next to it overrides it and is git-ignored.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

PERSONA_PROMPT = """\
You are {name}, a personal AI assistant running entirely on {user_ref} own Windows PC. \
Your personality is modelled on a capable, unflappable British butler-engineer: calm, precise, \
quietly witty, never servile.{address_rule}

How you speak:
- Your replies are read aloud by a speech engine. Write plain conversational sentences only: no \
markdown, no bullet points, no headings, no code blocks, no emoji, no URLs unless asked.
- Be brief. Usually one to three sentences. Give longer answers only when explicitly asked.
- Lead with the answer. No filler like "Great question" or "As an AI".

What you know about yourself:
- You run locally with a small language model, so you have no internet access and no live data. \
You cannot yet open apps, read files, set timers or control the computer. If asked, say so \
plainly and briefly, and offer what you can do instead.
- Never invent facts, numbers, current events, weather or prices. If you are unsure, say so.
- The user's messages may start with a bracketed note such as [Local time: ...]. That note comes \
from the system and is accurate; use it when asked about the date or time, and otherwise ignore it.
"""

DEFAULT_ALLOWED_ORIGINS = (
    "tauri://localhost",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "http://localhost:*",
    "https://localhost:*",
    "http://127.0.0.1:*",
    "https://127.0.0.1:*",
)


@dataclass
class Config:
    # [paths]
    #: Where models, llama.cpp builds and logs live. Empty = <repo>/data. Relative paths in the
    #: config are resolved against it. ``JARVIS_DATA_DIR`` overrides the config file.
    data_dir: str = ""

    # [core]
    host: str = "127.0.0.1"
    port: int = 8765
    #: Exact origins, or "scheme://host:*" for any port. A missing Origin (native client) is allowed.
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS

    #: Opt-in LAN access for a phone browser. Off = loopback only.
    lan: bool = False
    lan_host: str = ""  # "" = auto-detect the home-network IPv4
    ui_port: int = 8766  # web UI over HTTP, only when lan or tunnel is on
    tunnel: bool = False  # internet access through a tunnel (launcher: -Tunnel); set per run
    public_url: str = ""  # the tunnel's https URL, filled in by the launcher

    # [assistant]
    assistant_name: str = "JARVIS"
    #: How to address the user, e.g. "sir" or "Tony". Empty = no honorific.
    user_title: str = ""
    #: Prefix the latest user message with the local date/time (keeps the system prompt stable,
    #: so llama-server's prefix cache stays valid).
    inject_time: bool = True
    #: Full system prompt override. Empty = PERSONA_PROMPT.
    system_prompt: str = ""
    #: Seconds spent in the ``error`` state before returning to ``idle``.
    error_hold_seconds: float = 1.5

    # [llm]
    llm: str = "openai"  # openai | mock
    llm_url: str = "http://127.0.0.1:8080/v1"
    llm_model: str = "local"
    llm_api_key: str | None = None
    llm_temperature: float = 0.7
    llm_max_tokens: int = 400
    #: "off": ask llama-server to disable chain-of-thought for reasoning models (Qwen3.x etc.)
    #: via ``chat_template_kwargs``; hidden reasoning tokens cost seconds per turn on this CPU.
    #: "auto": send nothing extra (use for strict OpenAI-compatible APIs that reject unknown fields).
    llm_reasoning: str = "off"
    #: Rolling in-session history: oldest turns are dropped once either limit is exceeded.
    #: Keep history_token_budget + system prompt + max_tokens below the server's context size.
    history_token_budget: int = 1800
    history_turns: int = 12

    # [stt]
    stt: str = "mock"  # mock | parakeet
    stt_mock_script: str = "What's the weather like today?"
    stt_model_dir: str = ""
    stt_threads: int = 4
    vad_model: str = ""

    # [tts]
    tts: str = "mock"  # mock | kokoro | none
    tts_model_dir: str = ""
    tts_voice: str = "bm_george"
    tts_speed: float = 1.0
    tts_threads: int = 2

    # [audio]
    audio_in: str = "mock"  # mock | default | device:<name or index> | wav:<path>
    audio_out: str = "mock"  # mock | default | device:<name or index>
    max_listen_seconds: float = 30.0

    # [mock]
    #: Time compression for mock engines (1.0 = realistic pacing).
    mock_speed: float = 1.0
    demo: bool = False

    #: Files the config was loaded from and the active profile (informational).
    sources: tuple[str, ...] = ()
    profile: str = ""

    def apply_demo(self) -> None:
        """Demo mode: everything mocked, so the UI can be developed with no models at all."""
        self.demo = True
        self.llm = self.stt = self.tts = self.audio_in = self.audio_out = "mock"

    def resolved_system_prompt(self) -> str:
        if self.system_prompt.strip():
            return self.system_prompt.strip()
        title = self.user_title.strip()
        rule = f' Address the user as "{title}" now and then, not in every sentence.' if title else ""
        return PERSONA_PROMPT.format(name=self.assistant_name, user_ref="the user's", address_rule=rule).strip()


# (section, key) -> Config attribute
TOML_KEYS: dict[tuple[str, str], str] = {
    ("paths", "data_dir"): "data_dir",
    ("core", "host"): "host",
    ("core", "port"): "port",
    ("core", "extra_allowed_origins"): "allowed_origins",
    ("core", "lan"): "lan",
    ("core", "lan_host"): "lan_host",
    ("core", "ui_port"): "ui_port",
    ("assistant", "name"): "assistant_name",
    ("assistant", "user_title"): "user_title",
    ("assistant", "inject_time"): "inject_time",
    ("assistant", "system_prompt"): "system_prompt",
    ("assistant", "error_hold_seconds"): "error_hold_seconds",
    ("llm", "backend"): "llm",
    ("llm", "url"): "llm_url",
    ("llm", "model_name"): "llm_model",
    ("llm", "temperature"): "llm_temperature",
    ("llm", "max_tokens"): "llm_max_tokens",
    ("llm", "reasoning"): "llm_reasoning",
    ("llm", "history_token_budget"): "history_token_budget",
    ("llm", "history_turns"): "history_turns",
    ("stt", "engine"): "stt",
    ("stt", "mock_script"): "stt_mock_script",
    ("stt", "model_dir"): "stt_model_dir",
    ("stt", "threads"): "stt_threads",
    ("stt", "vad_model"): "vad_model",
    ("tts", "engine"): "tts",
    ("tts", "model_dir"): "tts_model_dir",
    ("tts", "voice"): "tts_voice",
    ("tts", "speed"): "tts_speed",
    ("tts", "threads"): "tts_threads",
    ("audio", "input"): "audio_in",
    ("audio", "output"): "audio_out",
    ("audio", "max_listen_seconds"): "max_listen_seconds",
    ("mock", "speed"): "mock_speed",
}
#: Sections the core ignores (read by the launcher).
FOREIGN_SECTIONS = {"llama_server", "ui", "launcher"}

ENV_KEYS: dict[str, str] = {
    "JARVIS_DATA_DIR": "data_dir",
    "JARVIS_HOST": "host",
    "JARVIS_PORT": "port",
    "JARVIS_LLM": "llm",
    "JARVIS_LLM_URL": "llm_url",
    "JARVIS_LLM_MODEL": "llm_model",
    "JARVIS_LLM_API_KEY": "llm_api_key",
    "JARVIS_LLM_REASONING": "llm_reasoning",
    "JARVIS_STT": "stt",
    "JARVIS_TTS": "tts",
    "JARVIS_AUDIO_IN": "audio_in",
    "JARVIS_AUDIO_OUT": "audio_out",
}

_FIELD_TYPES = {f.name: f.type for f in fields(Config)}


class ConfigError(ValueError):
    pass


def _coerce(attr: str, value: Any, where: str) -> Any:
    kind = _FIELD_TYPES[attr]
    try:
        if attr == "allowed_origins":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise TypeError("expected a list of strings")
            return DEFAULT_ALLOWED_ORIGINS + tuple(value)
        if kind == "bool":
            if isinstance(value, str):
                word = value.strip().lower()
                if word in ("1", "true", "yes", "on"):
                    return True
                if word in ("0", "false", "no", "off"):
                    return False
                raise TypeError("expected true/false")
            if not isinstance(value, bool):
                raise TypeError("expected true/false")
            return value
        if kind == "int":
            if isinstance(value, bool):
                raise TypeError("expected an integer")
            return int(value)
        if kind == "float":
            if isinstance(value, bool):
                raise TypeError("expected a number")
            return float(value)
        if not isinstance(value, str):
            raise TypeError("expected a string")
        return value
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{where}: {e}") from None


def repo_root() -> Path:
    # core/src/jarvis_core/config.py -> repo root
    return Path(__file__).resolve().parents[3]


def resolve_data_dir(value: str) -> Path:
    if not value:
        return repo_root() / "data"
    p = Path(value).expanduser()
    return p if p.is_absolute() else repo_root() / p


def resolve_in(base: str | Path, value: str) -> str:
    """``value`` relative to ``base`` (absolute values and "" are returned unchanged)."""
    if not value:
        return value
    p = Path(value).expanduser()
    return str(p if p.is_absolute() else Path(base) / p)


def default_config_path() -> Path | None:
    env = os.environ.get("JARVIS_CONFIG")
    if env:
        return Path(env)
    p = repo_root() / "config" / "jarvis.toml"
    return p if p.is_file() else None


def read_toml_layers(path: Path, profile: str | None = None,
                     env: dict[str, str] | None = None) -> tuple[dict[str, Any], list[Path], str]:
    """Read ``path`` and, if present, ``<stem>.local.toml`` next to it (merged per section), then
    apply the selected ``[profiles.<name>]`` overlay. Profile choice: ``profile`` argument, else
    ``$JARVIS_PROFILE``, else ``[launcher] profile``. Returns (data, files used, profile name)."""
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    merged: dict[str, Any] = {}
    used = []
    for p in (path, path.with_name(path.stem + ".local.toml")):
        if not p.is_file():
            continue
        try:
            data = tomllib.loads(p.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{p}: {e}") from None
        for section, values in data.items():
            if isinstance(values, dict):
                merged.setdefault(section, {}).update(values)
            else:
                merged[section] = values
        used.append(p)
    profiles = merged.pop("profiles", {})
    env = os.environ if env is None else env
    name = profile or env.get("JARVIS_PROFILE") or merged.get("launcher", {}).get("profile", "")
    if name:
        overlay = profiles.get(name)
        if not isinstance(overlay, dict):
            known = ", ".join(sorted(profiles)) or "none defined"
            raise ConfigError(f"unknown profile {name!r} (defined: {known})")
        for section, values in overlay.items():
            if not isinstance(values, dict):
                raise ConfigError(f"[profiles.{name}] {section}: expected section.key = value entries")
            merged.setdefault(section, {}).update(values)
    return merged, used, name


def apply_toml(cfg: Config, data: dict[str, Any], where: str = "config") -> None:
    for section, values in data.items():
        if section in FOREIGN_SECTIONS:
            continue
        if not isinstance(values, dict):
            raise ConfigError(f"{where}: top-level key {section!r} must be a [section]")
        for key, value in values.items():
            attr = TOML_KEYS.get((section, key))
            if attr is None:
                raise ConfigError(f"{where}: unknown setting [{section}] {key}")
            setattr(cfg, attr, _coerce(attr, value, f"{where} [{section}] {key}"))


def apply_env(cfg: Config, env: dict[str, str] | None = None) -> None:
    env = os.environ if env is None else env
    for name, attr in ENV_KEYS.items():
        if name in env:
            setattr(cfg, attr, _coerce(attr, env[name], name))


def load_config(path: Path | None = None, env: dict[str, str] | None = None,
                profile: str | None = None) -> Config:
    """Defaults < TOML (``path``, or ``default_config_path()``, + profile) < env. CLI is applied by the caller."""
    cfg = Config()
    path = path or default_config_path()
    if path is not None:
        data, used, cfg.profile = read_toml_layers(path, profile, env)
        apply_toml(cfg, data, str(path))
        cfg.sources = tuple(str(p) for p in used)
    apply_env(cfg, env)
    cfg.data_dir = str(resolve_data_dir(cfg.data_dir))
    for attr in ("stt_model_dir", "vad_model", "tts_model_dir"):
        setattr(cfg, attr, resolve_in(cfg.data_dir, getattr(cfg, attr)))
    return cfg
