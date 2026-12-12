"""``jarvis-core`` / ``python -m jarvis_core``: run the core WebSocket server."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

from . import __version__
from .assistant import Assistant
from .backends import build_engines
from .config import Config, ConfigError, apply_env, load_config
from .events import EventHub
from .interfaces import EngineError
from .server import CoreServer

log = logging.getLogger("jarvis_core")


# CLI flag dest -> Config attribute (applied only when the flag is given).
_CLI_TO_CFG = {
    "host": "host", "port": "port", "llm": "llm", "llm_url": "llm_url", "llm_model": "llm_model",
    "max_tokens": "llm_max_tokens", "temperature": "llm_temperature", "reasoning": "llm_reasoning",
    "stt": "stt", "stt_mock_script": "stt_mock_script", "tts": "tts", "tts_voice": "tts_voice",
    "audio_in": "audio_in", "audio_out": "audio_out", "mock_speed": "mock_speed",
}


def parse_args(argv: list[str] | None = None) -> Config:
    p = argparse.ArgumentParser(
        prog="jarvis-core",
        description="JARVIS core process (WebSocket server for the UI). Settings come from "
        "config/jarvis.toml (+ jarvis.local.toml), then JARVIS_* env vars, then these flags.",
    )
    p.add_argument("--version", action="version", version=f"jarvis-core {__version__}")
    p.add_argument("--config", type=Path, help="TOML config file (default: $JARVIS_CONFIG or <repo>/config/jarvis.toml)")
    p.add_argument("--profile", help="apply [profiles.<name>] from the config (e.g. low-memory)")
    p.add_argument("--no-config", action="store_true", help="ignore config files; built-in defaults + env + flags")
    p.add_argument("--demo", action="store_true", help="mock every engine (no models, no mic needed)")
    p.add_argument("--host", help="bind address (keep it loopback)")
    p.add_argument("--port", type=int, help="WebSocket port (default 8765)")
    p.add_argument("--llm", choices=["openai", "mock"], help="LLM backend")
    p.add_argument("--llm-url", help="OpenAI-compatible base URL (default http://127.0.0.1:8080/v1)")
    p.add_argument("--llm-model", help="model name sent to the server")
    p.add_argument("--max-tokens", type=int)
    p.add_argument("--temperature", type=float)
    p.add_argument("--reasoning", choices=["off", "auto"],
                   help="off: disable chain-of-thought on llama-server reasoning models (default); auto: send nothing extra")
    p.add_argument("--stt", choices=["mock", "parakeet"])
    p.add_argument("--stt-mock-script", help="what the mock STT 'hears'")
    p.add_argument("--tts", choices=["mock", "kokoro", "none"])
    p.add_argument("--tts-voice")
    p.add_argument("--audio-in", help="mock | default | device:<name|index> | wav:<path to WAV>")
    p.add_argument("--audio-out", help="mock | default | device:<name|index>")
    p.add_argument("--mock-speed", type=float, help="time compression for mocks")
    p.add_argument("--allow-origin", action="append", default=None, metavar="ORIGIN",
                   help="extra allowed browser Origin (repeatable; 'http://host:*' = any port)")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if a.verbose:
        for noisy in ("websockets", "httpx", "httpcore"):
            logging.getLogger(noisy).setLevel(logging.INFO)

    if a.no_config:
        cfg = Config()
        apply_env(cfg)
    else:
        cfg = load_config(a.config, profile=a.profile)
    for dest, attr in _CLI_TO_CFG.items():
        value = getattr(a, dest)
        if value is not None:
            setattr(cfg, attr, value)
    if a.allow_origin:
        cfg.allowed_origins = tuple(cfg.allowed_origins) + tuple(a.allow_origin)
    if a.demo:
        cfg.apply_demo()
    return cfg


async def run(cfg: Config) -> None:
    hub = EventHub()
    engines = build_engines(cfg)
    assistant = Assistant(cfg, engines, hub)
    server = CoreServer(assistant, hub, cfg.host, cfg.port, cfg.allowed_origins)
    await assistant.start()
    await server.start()
    log.info("config: %s%s", ", ".join(cfg.sources) or "built-in defaults",
             f" (profile: {cfg.profile})" if cfg.profile else "")
    log.info("backends: %s%s", engines.names(), "  [DEMO MODE]" if cfg.demo else "")
    health = asyncio.create_task(assistant.check_backends())

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows: rely on KeyboardInterrupt
            pass
    try:
        await stop.wait()
    finally:
        log.info("shutting down")
        health.cancel()
        await server.close()
        await assistant.aclose()


def main(argv: list[str] | None = None) -> int:
    try:
        cfg = parse_args(argv)
    except ConfigError as e:
        logging.basicConfig()
        log.error("bad configuration: %s", e)
        return 2
    try:
        asyncio.run(run(cfg))
    except KeyboardInterrupt:
        pass
    except (OSError, EngineError) as e:
        log.error("cannot start: %s", e)
        return 1
    except ValueError as e:
        log.error("bad configuration: %s", e)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
