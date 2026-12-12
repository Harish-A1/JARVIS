"""The runtime validator (jarvis_core.protocol) must agree with protocol/schema/*.json."""

import copy
import json

import jsonschema
import pytest

from jarvis_core.protocol import (
    CORE_TO_UI,
    PROTOCOL_VERSION,
    UI_TO_CORE,
    ErrorCode,
    IdGenerator,
    ProtocolError,
    decode,
    encode,
    major_of,
    make,
    validate,
)

from .conftest import PROTOCOL_DIR

EXAMPLES = {
    "core_to_ui": sorted((PROTOCOL_DIR / "examples" / "core-to-ui").glob("*.json")),
    "ui_to_core": sorted((PROTOCOL_DIR / "examples" / "ui-to-core").glob("*.json")),
}
INVALID = sorted((PROTOCOL_DIR / "examples" / "invalid").glob("*.json"))
DEFS = {"core_to_ui": "CoreToUi", "ui_to_core": "UiToCore"}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def schema_validator(schema, direction):
    sub = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{DEFS[direction]}"}
    return jsonschema.Draft202012Validator(sub)


def test_schema_is_valid_json_schema(schema):
    jsonschema.Draft202012Validator.check_schema(schema)
    assert PROTOCOL_VERSION in schema["$id"]


def test_every_message_type_has_an_example():
    for direction, spec in (("core_to_ui", CORE_TO_UI), ("ui_to_core", UI_TO_CORE)):
        types = {load(p)["type"] for p in EXAMPLES[direction]}
        assert types == set(spec), direction


def test_schema_and_runtime_know_the_same_types(schema):
    for direction, spec in (("core_to_ui", CORE_TO_UI), ("ui_to_core", UI_TO_CORE)):
        refs = [r["$ref"].split("/")[-1] for r in schema["$defs"][DEFS[direction]]["oneOf"]]
        schema_types = {schema["$defs"][r]["properties"]["type"]["const"] for r in refs}
        assert schema_types == set(spec)


@pytest.mark.parametrize("direction", ["core_to_ui", "ui_to_core"])
def test_examples_valid_in_schema_and_runtime(schema, direction):
    v = schema_validator(schema, direction)
    assert EXAMPLES[direction]
    for path in EXAMPLES[direction]:
        obj = load(path)
        v.validate(obj)
        validate(obj, direction)


@pytest.mark.parametrize("path", INVALID, ids=lambda p: p.stem)
def test_invalid_examples_rejected_by_schema_and_runtime(schema, path):
    obj = load(path)
    assert not jsonschema.Draft202012Validator(schema).is_valid(obj)
    for direction in ("core_to_ui", "ui_to_core"):
        with pytest.raises(ProtocolError):
            validate(obj, direction)


def _mutations():
    """Targeted invalid variants of valid examples: runtime and schema must both reject them."""
    base_ui = {"type": "user.text", "id": "u-1", "ts": 1, "payload": {"text": "hi"}}
    base_core = {"type": "audio.level", "id": "c-1", "ts": 1, "payload": {"source": "mic", "rms": 0.5}}
    cases = []

    def mut(base, direction, fn, name):
        obj = copy.deepcopy(base)
        fn(obj)
        cases.append(pytest.param(direction, obj, id=name))

    mut(base_ui, "ui_to_core", lambda o: o.update(id=""), "empty-id")
    mut(base_ui, "ui_to_core", lambda o: o.update(id=5), "int-id")
    mut(base_ui, "ui_to_core", lambda o: o.update(ts=-1), "negative-ts")
    mut(base_ui, "ui_to_core", lambda o: o.update(ts=True), "bool-ts")
    mut(base_ui, "ui_to_core", lambda o: o.update(ts=1.5), "float-ts")
    mut(base_ui, "ui_to_core", lambda o: o.update(payload=[]), "array-payload")
    mut(base_ui, "ui_to_core", lambda o: o.update(type="User.Text"), "bad-type-case")
    mut(base_ui, "ui_to_core", lambda o: o["payload"].update(text=""), "empty-text")
    mut(base_ui, "ui_to_core", lambda o: o["payload"].update(text="x" * 8001), "text-too-long")
    mut(base_ui, "ui_to_core", lambda o: o["payload"].update(text=3), "int-text")
    mut(base_ui, "ui_to_core", lambda o: o.pop("id"), "missing-id")
    mut(base_core, "core_to_ui", lambda o: o["payload"].update(rms=-0.1), "negative-rms")
    mut(base_core, "core_to_ui", lambda o: o["payload"].update(rms="0.5"), "string-rms")
    mut(base_core, "core_to_ui", lambda o: o["payload"].pop("source"), "missing-source")
    return cases


@pytest.mark.parametrize("direction,obj", _mutations())
def test_mutations_rejected_by_both(schema, direction, obj):
    assert not schema_validator(schema, direction).is_valid(obj)
    with pytest.raises(ProtocolError) as ei:
        validate(obj, direction)
    assert ei.value.code == ErrorCode.INVALID_MESSAGE


def test_extra_payload_fields_are_allowed_for_forward_compat(schema):
    obj = {"type": "ptt.start", "id": "u-1", "ts": 1, "payload": {"future_field": True}}
    schema_validator(schema, "ui_to_core").validate(obj)
    validate(obj, "ui_to_core")


def test_direction_matters():
    core_only = {"type": "assistant.delta", "id": "c-1", "ts": 1, "payload": {"text": "x"}}
    with pytest.raises(ProtocolError) as ei:
        validate(core_only, "ui_to_core")
    assert ei.value.code == ErrorCode.UNKNOWN_TYPE
    assert ei.value.ref_id == "c-1"


def test_decode_errors():
    with pytest.raises(ProtocolError) as ei:
        decode("{not json")
    assert ei.value.code == ErrorCode.INVALID_MESSAGE
    with pytest.raises(ProtocolError):
        decode(b'{"type":"cancel"}')
    with pytest.raises(ProtocolError):
        decode("[]")


def test_make_encode_decode_roundtrip(schema):
    ids = IdGenerator("u")
    msg = make("user.text", {"text": "héllo"}, id=ids())
    assert msg.id == "u-1" and ids() == "u-2"
    raw = encode(msg)
    assert "héllo" in raw  # UTF-8, not \u-escaped
    back = decode(raw, "ui_to_core")
    assert back == msg
    schema_validator(schema, "ui_to_core").validate(json.loads(raw))


def test_major_of():
    assert major_of("1.0") == 1
    assert major_of("2.13") == 2
    assert major_of("1") is None
    assert major_of(None) is None
