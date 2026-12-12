"""In-process fan-out of core->ui events. The WebSocket server is one subscriber; tests are another."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from .protocol import IdGenerator, Message, make

log = logging.getLogger(__name__)

Subscriber = Callable[[Message], None]


class EventHub:
    def __init__(self) -> None:
        self._subscribers: list[Subscriber] = []
        self._ids = IdGenerator("c")

    def subscribe(self, fn: Subscriber) -> Callable[[], None]:
        """Register a *non-blocking* callback. Returns an unsubscribe function."""
        self._subscribers.append(fn)
        return lambda: self._subscribers.remove(fn) if fn in self._subscribers else None

    def make(self, mtype: str, payload: dict[str, Any] | None = None) -> Message:
        """Build a core->ui message with a fresh id without publishing it."""
        return make(mtype, payload, id=self._ids())

    def emit(self, mtype: str, payload: dict[str, Any] | None = None) -> Message:
        msg = self.make(mtype, payload)
        for fn in list(self._subscribers):
            try:
                fn(msg)
            except Exception:  # a broken subscriber must not break the assistant
                log.exception("event subscriber failed")
        return msg
