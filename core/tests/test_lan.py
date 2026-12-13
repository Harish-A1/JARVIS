"""Opt-in LAN mode: off by default, pairing, origins, static UI, text-only remote turns."""

import asyncio
import json
import urllib.error
import urllib.request

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

import jarvis_core.server as server_mod
from jarvis_core.assistant import Assistant
from jarvis_core.backends import build_engines
from jarvis_core.cli import parse_args
from jarvis_core.config import DEFAULT_ALLOWED_ORIGINS, Config
from jarvis_core.events import EventHub
from jarvis_core.lan import (
    Adapter,
    choose_lan_ip,
    load_token,
    pairing_url,
    resolve_lan_host,
    start_static_server,
    token_matches,
)
from jarvis_core.server import CoreServer

from .conftest import fast_config

TOKEN = "t" * 32
LAN_ORIGIN = "http://192.168.0.101:8766"


def msg(mtype, payload=None, id="u-1"):
    return json.dumps({"type": mtype, "id": id, "ts": 1, "payload": payload or {}})


def hello(token=None):
    payload = {"client": "phone", "protocol_version": "1.1"}
    if token is not None:
        payload["auth"] = {"token": token}
    return msg("hello", payload)


async def recv(ws, timeout=5.0):
    return json.loads(await asyncio.wait_for(ws.recv(), timeout))


class Spy:
    def __init__(self, inner):
        self.inner, self.calls = inner, 0

    def __getattr__(self, name):
        attr = getattr(self.inner, name)
        if name not in ("synthesize", "play"):
            return attr

        def wrapped(*a, **k):
            self.calls += 1
            return attr(*a, **k)

        return wrapped


@pytest.fixture
async def make_server(monkeypatch):
    monkeypatch.setattr(server_mod, "AUTH_FAIL_DELAY_S", 0.01)
    made = []

    async def factory(remote=True, lan=True):
        cfg = fast_config()
        engines = build_engines(cfg)
        engines.tts, engines.audio_out = Spy(engines.tts), Spy(engines.audio_out)
        hub = EventHub()
        assistant = Assistant(cfg, engines, hub)
        await assistant.start()
        srv = CoreServer(assistant, hub, "127.0.0.1", 0, (*DEFAULT_ALLOWED_ORIGINS, LAN_ORIGIN) if lan else
                         DEFAULT_ALLOWED_ORIGINS, lan_host="127.0.0.1" if lan else None, token=TOKEN if lan else None)
        if remote:  # otherwise the real loopback check applies
            srv._is_remote = lambda ws: True
        await srv.start()
        srv.url = f"ws://127.0.0.1:{srv.port}"
        made.append((srv, assistant))
        return srv, engines

    yield factory
    for srv, assistant in made:
        await srv.close()
        await assistant.aclose()


def test_lan_is_off_by_default():
    cfg = Config()
    assert cfg.lan is False and cfg.host == "127.0.0.1"
    assert parse_args([]).lan is False
    assert parse_args(["--lan"]).lan is True


async def test_lan_off_binds_loopback_only(make_server):
    srv, _ = await make_server(remote=False, lan=False)
    assert {s.getsockname()[0] for s in srv._server.sockets} == {"127.0.0.1"}
    with pytest.raises(InvalidStatus):
        async with connect(srv.url, proxy=None, origin=LAN_ORIGIN):
            pass


@pytest.mark.parametrize("first", [hello(), hello("wrong"), msg("user.text", {"text": "hi"}), "junk"])
async def test_unpaired_remote_client_gets_nothing_but_unauthorized(make_server, first):
    srv, _ = await make_server()
    async with connect(srv.url, proxy=None, origin=LAN_ORIGIN) as ws:
        await ws.send(first)
        reply = await recv(ws)
        assert reply["type"] == "error" and reply["payload"]["code"] == "unauthorized"
        with pytest.raises(ConnectionClosed) as e:
            await recv(ws)
        assert e.value.rcvd.code == 4003
    assert srv.assistant.state.value == "idle" and not srv.clients


async def test_repeated_failures_are_refused(make_server):
    srv, _ = await make_server()
    for _ in range(server_mod.AUTH_MAX_FAILURES):
        async with connect(srv.url, proxy=None) as ws:
            await ws.send(hello("wrong"))
            await recv(ws)
    async with connect(srv.url, proxy=None) as ws:
        await ws.send(hello(TOKEN))
        assert (await recv(ws))["payload"]["code"] == "unauthorized"


async def test_paired_phone_turn_is_text_only(make_server):
    srv, engines = await make_server()
    async with connect(srv.url, proxy=None, origin=LAN_ORIGIN) as ws:
        await ws.send(hello(TOKEN))
        assert (await recv(ws))["type"] == "hello"
        await recv(ws)  # snapshot
        await ws.send(msg("ptt.start"))
        assert (await recv(ws))["payload"]["code"] == "invalid_state"
        await ws.send(msg("user.text", {"text": "hi"}))
        seen = []
        while not (seen and seen[-1]["type"] == "state.changed" and seen[-1]["payload"]["state"] == "idle"):
            seen.append(await recv(ws))
    types = [m["type"] for m in seen]
    assert "assistant.done" in types and "audio.level" not in types
    assert [m["payload"]["state"] for m in seen if m["type"] == "state.changed"] == ["thinking", "idle"]
    assert engines.tts.calls == 0 and engines.audio_out.calls == 0


async def test_loopback_client_needs_no_token_and_still_speaks(make_server):
    srv, engines = await make_server(remote=False)
    async with connect(srv.url, proxy=None) as ws:
        assert (await recv(ws))["type"] == "hello"  # greeted immediately, as without LAN
        await recv(ws)
        await ws.send(msg("user.text", {"text": "hi"}))
        while True:
            m = await recv(ws)
            if m["type"] == "state.changed" and m["payload"]["state"] == "idle":
                break
    assert engines.tts.calls > 0 and engines.audio_out.calls > 0


def test_token_is_persistent_strong_and_replaceable(tmp_path):
    a = load_token(tmp_path)
    assert len(a) >= 32 and load_token(tmp_path) == a
    b = load_token(tmp_path, regenerate=True)
    assert b != a and load_token(tmp_path) == b
    assert token_matches(b, b) and not token_matches(b, a) and not token_matches(b, None)
    url = pairing_url("192.168.0.101", 8766, b)
    assert url == f"http://192.168.0.101:8766/#pair={b}" and "?" not in url


def test_adapter_choice_skips_virtual_and_vpn():
    adapters = [
        Adapter("VirtualBox Host-Only", "VirtualBox Host-Only Ethernet Adapter", "192.168.56.1"),
        Adapter("vEthernet (WSL)", "Hyper-V Virtual Ethernet Adapter", "172.20.0.1"),
        Adapter("Tailscale", "Tailscale Tunnel", "100.64.1.2", True),
        Adapter("Wi-Fi", "Intel Wi-Fi", "192.168.0.108", True, 35),
        Adapter("Ethernet", "Realtek PCIe GbE", "192.168.0.101", True, 25),
    ]
    assert choose_lan_ip(adapters) == "192.168.0.101"
    assert choose_lan_ip(adapters[:3]) is None
    for bad in ("0.0.0.0", "::", "nonsense"):
        with pytest.raises(ValueError):
            resolve_lan_host(bad)


def test_static_server_serves_only_the_built_ui(tmp_path):
    with pytest.raises(ValueError, match="not built"):
        start_static_server(tmp_path, "127.0.0.1", 0)
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<p>ui</p>", encoding="utf-8")
    (tmp_path / "lan_token.txt").write_text("secret", encoding="utf-8")
    server = start_static_server(dist, "127.0.0.1", 0)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        assert op.open(base + "/", timeout=5).read() == b"<p>ui</p>"
        for path in ("/../lan_token.txt", "/%2e%2e/lan_token.txt", "/assets/"):
            with pytest.raises(urllib.error.HTTPError) as e:
                op.open(base + path, timeout=5)
            assert e.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
