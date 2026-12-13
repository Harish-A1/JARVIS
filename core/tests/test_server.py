"""WebSocket server end-to-end: real sockets, mock engines."""

import asyncio
import json

import jsonschema
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from jarvis_core.assistant import Assistant
from jarvis_core.backends import build_engines
from jarvis_core.config import DEFAULT_ALLOWED_ORIGINS
from jarvis_core.events import EventHub
from jarvis_core.server import CoreServer, origin_allowed

from .conftest import fast_config


@pytest.fixture
async def server(schema):
    cfg = fast_config()
    hub = EventHub()
    assistant = Assistant(cfg, build_engines(cfg), hub)
    await assistant.start()
    srv = CoreServer(assistant, hub, "127.0.0.1", 0, DEFAULT_ALLOWED_ORIGINS)
    await srv.start()
    srv.url = f"ws://127.0.0.1:{srv.port}"
    srv.validator = jsonschema.Draft202012Validator(
        {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": "#/$defs/CoreToUi"}
    )
    yield srv
    await srv.close()
    await assistant.aclose()


def msg(mtype, payload=None, id="u-1"):
    return json.dumps({"type": mtype, "id": id, "ts": 1765522800000, "payload": payload or {}})


async def recv(ws, srv, timeout=5.0):
    m = json.loads(await asyncio.wait_for(ws.recv(), timeout))
    srv.validator.validate(m)  # everything the core sends must match the schema
    return m


async def recv_until(ws, srv, pred, timeout=5.0):
    got = []
    while True:
        m = await recv(ws, srv, timeout)
        got.append(m)
        if pred(m):
            return got


async def test_hello_snapshot_and_text_turn(server):
    async with connect(server.url, proxy=None) as ws:
        hello = await recv(ws, server)
        assert hello["type"] == "hello" and hello["payload"]["protocol_version"] == "1.1"
        snap = await recv(ws, server)
        assert snap["type"] == "state.changed" and snap["payload"] == {"state": "idle"}

        await ws.send(msg("hello", {"client": "pytest", "protocol_version": "1.0"}))
        await ws.send(msg("user.text", {"text": "Hello"}, id="u-2"))
        got = await recv_until(
            ws, server, lambda m: m["type"] == "state.changed" and m["payload"]["state"] == "idle"
        )
        types = [m["type"] for m in got if m["type"] != "audio.level"]
        assert types[0] == "state.changed" and "assistant.delta" in types and "assistant.done" in types
        assert [m["payload"]["state"] for m in got if m["type"] == "state.changed"] == ["thinking", "speaking", "idle"]
        ids = [m["id"] for m in got]
        assert len(set(ids)) == len(ids)


async def test_events_broadcast_to_all_clients(server):
    async with connect(server.url, proxy=None) as a, connect(server.url, proxy=None) as b:
        for ws in (a, b):
            await recv(ws, server)
            await recv(ws, server)
        await a.send(msg("ptt.start"))
        for ws in (a, b):
            m = await recv(ws, server)
            assert m["type"] == "state.changed" and m["payload"]["state"] == "listening"
        await b.send(msg("cancel"))
        for ws in (a, b):
            m = await recv_until(ws, server, lambda m: m["type"] == "state.changed")
            assert m[-1]["payload"]["state"] == "idle"


async def test_invalid_messages_get_errors_but_connection_survives(server):
    async with connect(server.url, proxy=None) as ws:
        await recv(ws, server)
        await recv(ws, server)

        await ws.send("{not json")
        e = await recv(ws, server)
        assert e["type"] == "error" and e["payload"]["code"] == "invalid_message"

        await ws.send(msg("user.text", {"text": "   "}, id="u-7"))
        e = await recv(ws, server)
        assert e["payload"]["code"] == "invalid_message" and e["payload"]["ref_id"] == "u-7"

        await ws.send(msg("user.dance", id="u-8"))
        e = await recv(ws, server)
        assert e["payload"]["code"] == "unknown_type" and e["payload"]["ref_id"] == "u-8"

        await ws.send(b"\x00\x01")
        e = await recv(ws, server)
        assert e["payload"]["code"] == "invalid_message"

        # still alive and in idle: protocol errors never change state
        assert server.assistant.state.value == "idle"
        await ws.send(msg("ptt.start"))
        m = await recv(ws, server)
        assert m["payload"]["state"] == "listening"


async def test_major_version_mismatch_closes_with_4001(server):
    async with connect(server.url, proxy=None) as ws:
        await recv(ws, server)
        await recv(ws, server)
        await ws.send(msg("hello", {"client": "future-ui", "protocol_version": "2.0"}))
        e = await recv(ws, server)
        assert e["payload"]["code"] == "unsupported_version" and e["payload"]["fatal"] is True
        with pytest.raises(ConnectionClosed) as ei:
            await asyncio.wait_for(ws.recv(), 5)
        assert ei.value.rcvd.code == 4001


async def test_minor_version_difference_is_fine(server):
    async with connect(server.url, proxy=None) as ws:
        await recv(ws, server)
        await recv(ws, server)
        await ws.send(msg("hello", {"client": "newer-ui", "protocol_version": "1.7"}))
        await ws.send(msg("ptt.start"))
        m = await recv(ws, server)
        assert m["type"] == "state.changed"


@pytest.mark.parametrize("origin", ["http://localhost:1420", "tauri://localhost", "http://tauri.localhost"])
async def test_allowed_origins_connect(server, origin):
    async with connect(server.url, proxy=None, origin=origin) as ws:
        assert (await recv(ws, server))["type"] == "hello"


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://localhost.evil.example:80"])
async def test_foreign_origins_rejected(server, origin):
    with pytest.raises(InvalidStatus) as ei:
        async with connect(server.url, proxy=None, origin=origin):
            pass
    assert ei.value.response.status_code == 403


def test_origin_matching():
    allowed = DEFAULT_ALLOWED_ORIGINS
    assert origin_allowed(None, allowed)
    assert origin_allowed("http://127.0.0.1:5173", allowed)
    assert origin_allowed("http://localhost", allowed)
    assert origin_allowed("HTTP://LOCALHOST:5173", allowed)
    assert not origin_allowed("http://localhost:5173.evil.com", allowed)
    assert not origin_allowed("http://localhost:abc", allowed)
    assert not origin_allowed("https://example.com", allowed)
    assert origin_allowed("https://example.com", allowed + ("https://example.com",))
