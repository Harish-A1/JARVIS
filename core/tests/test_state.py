import pytest

from jarvis_core.state import TRANSITIONS, InvalidTransition, State, StateMachine, Trigger

S, T = State, Trigger


def test_starts_idle():
    assert StateMachine().state is S.IDLE


@pytest.mark.parametrize(
    "path",
    [
        # text turn with speech
        [(T.USER_TEXT, S.THINKING), (T.SPEECH_START, S.SPEAKING), (T.TURN_COMPLETE, S.IDLE)],
        # text turn without TTS
        [(T.USER_TEXT, S.THINKING), (T.TURN_COMPLETE, S.IDLE)],
        # voice turn
        [(T.PTT_START, S.LISTENING), (T.PTT_STOP, S.THINKING), (T.SPEECH_START, S.SPEAKING), (T.TURN_COMPLETE, S.IDLE)],
        # failure and recovery
        [(T.USER_TEXT, S.THINKING), (T.FAIL, S.ERROR), (T.RECOVER, S.IDLE)],
        # barge-in by push-to-talk while speaking
        [(T.USER_TEXT, S.THINKING), (T.SPEECH_START, S.SPEAKING), (T.PTT_START, S.LISTENING)],
        # new text pre-empts listening / error
        [(T.PTT_START, S.LISTENING), (T.USER_TEXT, S.THINKING)],
        [(T.USER_TEXT, S.THINKING), (T.FAIL, S.ERROR), (T.USER_TEXT, S.THINKING)],
    ],
)
def test_valid_paths(path):
    sm = StateMachine()
    for trigger, expected in path:
        assert sm.fire(trigger).state is expected


@pytest.mark.parametrize("state", [S.LISTENING, S.THINKING, S.SPEAKING, S.ERROR])
def test_cancel_from_any_active_state_goes_idle(state):
    sm = StateMachine(state)
    assert sm.fire(T.CANCEL).state is S.IDLE


@pytest.mark.parametrize(
    "state,trigger",
    [
        (S.IDLE, T.PTT_STOP),
        (S.IDLE, T.SPEECH_START),
        (S.IDLE, T.TURN_COMPLETE),
        (S.IDLE, T.CANCEL),
        (S.IDLE, T.RECOVER),
        (S.LISTENING, T.PTT_START),
        (S.LISTENING, T.SPEECH_START),
        (S.LISTENING, T.TURN_COMPLETE),
        (S.SPEAKING, T.PTT_STOP),
        (S.SPEAKING, T.SPEECH_START),
        (S.THINKING, T.RECOVER),
        (S.ERROR, T.FAIL),
        (S.ERROR, T.TURN_COMPLETE),
    ],
)
def test_invalid_transitions_raise_and_keep_state(state, trigger):
    sm = StateMachine(state)
    with pytest.raises(InvalidTransition):
        sm.fire(trigger)
    assert sm.state is state
    assert sm.try_fire(trigger) is None


def test_table_is_total_over_known_targets():
    # every state is reachable and idle is reachable from every state
    targets = set(TRANSITIONS.values())
    assert targets == set(State)
    for s in State:
        if s is not S.IDLE:
            assert any(src is s and dst is S.IDLE for (src, _), dst in TRANSITIONS.items())


def test_listeners_receive_transitions_with_turn_id():
    sm = StateMachine()
    seen = []
    sm.add_listener(seen.append)
    sm.fire(T.USER_TEXT, "t-9")
    sm.fire(T.TURN_COMPLETE, "t-9")
    assert [(t.previous, t.state, t.trigger, t.turn_id) for t in seen] == [
        (S.IDLE, S.THINKING, T.USER_TEXT, "t-9"),
        (S.THINKING, S.IDLE, T.TURN_COMPLETE, "t-9"),
    ]


def test_listener_not_called_on_invalid_transition():
    sm = StateMachine()
    seen = []
    sm.add_listener(seen.append)
    sm.try_fire(T.CANCEL)
    assert seen == []
