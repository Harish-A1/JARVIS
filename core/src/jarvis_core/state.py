"""Assistant state machine (pure, synchronous, no I/O).

States and transitions are documented in protocol/README.md §4. The :class:`Assistant` drives
this machine; listeners turn transitions into ``state.changed`` events.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class State(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    ERROR = "error"


class Trigger(StrEnum):
    PTT_START = "ptt_start"          # push-to-talk pressed
    PTT_STOP = "ptt_stop"            # push-to-talk released / capture ended
    USER_TEXT = "user_text"          # typed input
    SPEECH_START = "speech_start"    # first TTS audio is playing
    TURN_COMPLETE = "turn_complete"  # reply fully delivered (or nothing to reply to)
    CANCEL = "cancel"                # user cancel / pre-emption
    FAIL = "fail"                    # a turn failed
    RECOVER = "recover"              # leave the error state


S, T = State, Trigger
_ANY_ACTIVE = (S.LISTENING, S.THINKING, S.SPEAKING, S.ERROR)

TRANSITIONS: dict[tuple[State, Trigger], State] = {
    # Starting a turn. From any non-idle state this is pre-emption: the caller must have
    # cancelled the running turn first (Assistant does).
    **{(s, T.PTT_START): S.LISTENING for s in (S.IDLE, S.THINKING, S.SPEAKING, S.ERROR)},
    **{(s, T.USER_TEXT): S.THINKING for s in (S.IDLE, S.LISTENING, S.THINKING, S.SPEAKING, S.ERROR)},
    (S.LISTENING, T.PTT_STOP): S.THINKING,
    (S.THINKING, T.SPEECH_START): S.SPEAKING,
    (S.THINKING, T.TURN_COMPLETE): S.IDLE,
    (S.SPEAKING, T.TURN_COMPLETE): S.IDLE,
    **{(s, T.CANCEL): S.IDLE for s in _ANY_ACTIVE},
    **{(s, T.FAIL): S.ERROR for s in (S.IDLE, S.LISTENING, S.THINKING, S.SPEAKING)},
    (S.ERROR, T.RECOVER): S.IDLE,
}


class InvalidTransition(Exception):
    def __init__(self, state: State, trigger: Trigger):
        super().__init__(f"trigger {trigger.value!r} is not valid in state {state.value!r}")
        self.state = state
        self.trigger = trigger


@dataclass(frozen=True, slots=True)
class Transition:
    previous: State
    state: State
    trigger: Trigger
    turn_id: str | None


Listener = Callable[[Transition], None]


class StateMachine:
    def __init__(self, initial: State = State.IDLE):
        self._state = initial
        self._listeners: list[Listener] = []

    @property
    def state(self) -> State:
        return self._state

    def add_listener(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def can_fire(self, trigger: Trigger) -> bool:
        return (self._state, trigger) in TRANSITIONS

    def fire(self, trigger: Trigger, turn_id: str | None = None) -> Transition:
        """Apply ``trigger``. Raises :class:`InvalidTransition` if not allowed."""
        target = TRANSITIONS.get((self._state, trigger))
        if target is None:
            raise InvalidTransition(self._state, trigger)
        tr = Transition(self._state, target, trigger, turn_id)
        self._state = target
        for listener in list(self._listeners):
            listener(tr)
        return tr

    def try_fire(self, trigger: Trigger, turn_id: str | None = None) -> Transition | None:
        """Like :meth:`fire` but returns ``None`` instead of raising."""
        if not self.can_fire(trigger):
            return None
        return self.fire(trigger, turn_id)
