"""Runtime side of the core <-> UI protocol (protocol/README.md, protocol/schema/*.json).

The JSON Schema is the source of truth. This module is a small dependency-free validator that
mirrors it (``tests/test_protocol.py`` checks the two agree), plus helpers to build messages.
"""

from __future__ import annotations

import itertools
import json
import math
import re
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

PROTOCOL_VERSION = "1.1"
PROTOCOL_MAJOR = int(PROTOCOL_VERSION.split(".")[0])
MAX_USER_TEXT = 8000
CLOSE_UNSUPPORTED_VERSION = 4001
CLOSE_UNAUTHORIZED = 4003

Direction = Literal["core_to_ui", "ui_to_core"]


class ErrorCode(StrEnum):
    INVALID_MESSAGE = "invalid_message"
    UNKNOWN_TYPE = "unknown_type"
    UNSUPPORTED_VERSION = "unsupported_version"
    UNAUTHORIZED = "unauthorized"
    INVALID_STATE = "invalid_state"
    LLM_UNAVAILABLE = "llm_unavailable"
    LLM_ERROR = "llm_error"
    STT_ERROR = "stt_error"
    TTS_ERROR = "tts_error"
    AUDIO_ERROR = "audio_error"
    INTERNAL = "internal"


class ProtocolError(Exception):
    """A received message is not valid. ``code`` is an :class:`ErrorCode` value."""

    def __init__(self, code: str, message: str, ref_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.ref_id = ref_id


@dataclass(frozen=True, slots=True)
class Message:
    type: str
    id: str
    ts: int
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "id": self.id, "ts": self.ts, "payload": self.payload}


# --------------------------------------------------------------------------- field validators
# Each validator returns None if OK, else an error string. Mirrors the JSON Schema.

STATES = ("idle", "listening", "thinking", "speaking", "error")
_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+$")
_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_TYPE_RE = re.compile(r"^[a-z]+(\.[a-z_]+)*$")


def _str(min_len: int = 0, max_len: int | None = None, nonblank: bool = False):
    def check(v: Any) -> str | None:
        if not isinstance(v, str):
            return "must be a string"
        if len(v) < min_len:
            return f"must be at least {min_len} characters"
        if max_len is not None and len(v) > max_len:
            return f"must be at most {max_len} characters"
        if nonblank and not v.strip():
            return "must contain non-whitespace text"
        return None

    return check


def _regex(rx: re.Pattern[str]):
    def check(v: Any) -> str | None:
        if not isinstance(v, str) or not rx.search(v):
            return f"must match {rx.pattern}"
        return None

    return check


def _enum(*values: str):
    def check(v: Any) -> str | None:
        return None if isinstance(v, str) and v in values else f"must be one of {list(values)}"

    return check


def _bool(v: Any) -> str | None:
    return None if isinstance(v, bool) else "must be a boolean"


def _unit_number(v: Any) -> str | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return "must be a number"
    return None if 0 <= v <= 1 else "must be between 0 and 1"


def _obj(v: Any) -> str | None:
    return None if isinstance(v, dict) else "must be an object"


def _str_map(v: Any) -> str | None:
    if not isinstance(v, dict) or not all(isinstance(x, str) for x in v.values()):
        return "must be an object of strings"
    return None


def _capabilities(v: Any) -> str | None:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        return "must be an array of strings"
    return None if len(set(v)) == len(v) else "must not contain duplicates"


def _rate(v: Any) -> str | None:
    return None if isinstance(v, int) and not isinstance(v, bool) and v > 0 else "must be a positive integer"


_turn_id = _str(1, 128)
_state = _enum(*STATES)

# type -> {field: (validator, required)}. Extra payload fields are allowed (forward compat).
FieldSpec = dict[str, tuple[Any, bool]]
CORE_TO_UI: dict[str, FieldSpec] = {
    "hello": {
        "protocol_version": (_regex(_VERSION_RE), True),
        "capabilities": (_capabilities, True),
        "server": (_obj, False),
        "backends": (_str_map, False),
    },
    "state.changed": {"state": (_state, True), "previous": (_state, False), "turn_id": (_turn_id, False)},
    "audio.level": {"source": (_enum("mic", "tts"), True), "rms": (_unit_number, True)},
    "transcript.partial": {"text": (_str(), True), "turn_id": (_turn_id, False)},
    "transcript.final": {"text": (_str(), True), "turn_id": (_turn_id, False)},
    "assistant.delta": {"text": (_str(1), True), "turn_id": (_turn_id, False)},
    "assistant.done": {
        "text": (_str(), True),
        "turn_id": (_turn_id, False),
        "finish_reason": (_enum("stop", "length", "cancelled", "error"), False),
    },
    "audio.start": {
        "format": (_enum("pcm_s16le"), True),
        "rate": (_rate, True),
        "channels": (_rate, True),
    },
    "audio.end": {"cancelled": (_bool, False)},
    "error": {
        "code": (_regex(_CODE_RE), True),
        "message": (_str(), True),
        "fatal": (_bool, False),
        "turn_id": (_turn_id, False),
        "ref_id": (_str(), False),
    },
}
def _auth(v: Any) -> str | None:
    if not isinstance(v, dict) or not isinstance(v.get("token"), str) or not 1 <= len(v["token"]) <= 256:
        return "must be an object with a token string"
    return None


UI_TO_CORE: dict[str, FieldSpec] = {
    "hello": {"client": (_str(1), True), "protocol_version": (_regex(_VERSION_RE), True), "auth": (_auth, False),
              "capabilities": (_capabilities, False)},
    "user.text": {"text": (_str(1, MAX_USER_TEXT, nonblank=True), True)},
    "ptt.start": {},
    "ptt.stop": {},
    "cancel": {},
}
SPECS: dict[Direction, dict[str, FieldSpec]] = {"core_to_ui": CORE_TO_UI, "ui_to_core": UI_TO_CORE}
_ENVELOPE_KEYS = {"type", "id", "ts", "payload"}


def validate(obj: Any, direction: Direction) -> Message:
    """Validate a decoded JSON value as a message travelling in ``direction``.

    Raises :class:`ProtocolError` (``invalid_message`` or ``unknown_type``).
    """
    if not isinstance(obj, dict):
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, "message must be a JSON object")
    ref = obj.get("id") if isinstance(obj.get("id"), str) else None

    def bad(msg: str) -> ProtocolError:
        return ProtocolError(ErrorCode.INVALID_MESSAGE, msg, ref)

    missing = _ENVELOPE_KEYS - obj.keys()
    if missing:
        raise bad(f"missing envelope field(s): {sorted(missing)}")
    extra = obj.keys() - _ENVELOPE_KEYS
    if extra:
        raise bad(f"unexpected envelope field(s): {sorted(extra)}")
    mtype, mid, ts, payload = obj["type"], obj["id"], obj["ts"], obj["payload"]
    if not isinstance(mtype, str) or not _TYPE_RE.match(mtype):
        raise bad("type: must be a dotted lowercase string")
    if not isinstance(mid, str) or not 1 <= len(mid) <= 128:
        raise bad("id: must be a string of 1-128 characters")
    if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0:
        raise bad("ts: must be a non-negative integer (epoch milliseconds)")
    if not isinstance(payload, dict):
        raise bad("payload: must be an object")

    spec = SPECS[direction].get(mtype)
    if spec is None:
        raise ProtocolError(ErrorCode.UNKNOWN_TYPE, f"unknown message type {mtype!r}", ref)
    for field, (check, required) in spec.items():
        if field not in payload:
            if required:
                raise bad(f"payload.{field}: required")
            continue
        err = check(payload[field])
        if err:
            raise bad(f"payload.{field}: {err}")
    return Message(mtype, mid, ts, payload)


def decode(raw: str | bytes, direction: Direction = "ui_to_core") -> Message:
    """Parse and validate one WebSocket frame."""
    if isinstance(raw, bytes):
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, "binary frames are not supported; send JSON text")
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise ProtocolError(ErrorCode.INVALID_MESSAGE, f"invalid JSON: {e}") from None
    return validate(obj, direction)


# --------------------------------------------------------------------------- building messages

class IdGenerator:
    """Per-sender message ids: ``<prefix>-1``, ``<prefix>-2``, ..."""

    def __init__(self, prefix: str = "c"):
        self._prefix = prefix
        self._counter = itertools.count(1)

    def __call__(self) -> str:
        return f"{self._prefix}-{next(self._counter)}"


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def make(mtype: str, payload: dict[str, Any] | None = None, *, id: str, ts: int | None = None) -> Message:
    return Message(mtype, id, now_ms() if ts is None else ts, payload or {})


def encode(msg: Message) -> str:
    return json.dumps(msg.to_dict(), ensure_ascii=False, separators=(",", ":"))


def major_of(version: str) -> int | None:
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        return None
    return int(version.split(".")[0])
