from __future__ import annotations

import json
from pathlib import Path

import pytest

from jarvis_core.assistant import Assistant
from jarvis_core.backends import build_engines
from jarvis_core.config import Config
from jarvis_core.events import EventHub
from jarvis_core.protocol import Message, validate

REPO = Path(__file__).resolve().parents[2]
PROTOCOL_DIR = REPO / "protocol"
SCHEMA_PATH = PROTOCOL_DIR / "schema" / "jarvis-protocol.schema.json"


class Recorder:
    """Collects every core->ui event and validates it against the runtime protocol rules."""

    def __init__(self, hub: EventHub):
        self.events: list[Message] = []
        hub.subscribe(self._on)

    def _on(self, msg: Message) -> None:
        # Every emitted event must be a valid core->ui message.
        validate(json.loads(json.dumps(msg.to_dict())), "core_to_ui")
        self.events.append(msg)

    def types(self, skip_levels: bool = True) -> list[str]:
        return [m.type for m in self.events if not (skip_levels and m.type == "audio.level")]

    def states(self) -> list[str]:
        return [m.payload["state"] for m in self.events if m.type == "state.changed"]

    def of(self, mtype: str) -> list[Message]:
        return [m for m in self.events if m.type == mtype]


def fast_config(**overrides) -> Config:
    cfg = Config()
    cfg.apply_demo()
    cfg.mock_speed = 200.0
    cfg.error_hold_seconds = 0.05
    for k, v in overrides.items():
        setattr(cfg, k, v)
    return cfg


@pytest.fixture
def make_assistant():
    created: list[Assistant] = []

    async def factory(engines=None, **overrides):
        cfg = fast_config(**overrides)
        hub = EventHub()
        rec = Recorder(hub)
        a = Assistant(cfg, engines or build_engines(cfg), hub)
        await a.start()
        created.append(a)
        return a, rec

    yield factory


@pytest.fixture
def schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
