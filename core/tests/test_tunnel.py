"""Internet (tunnel) mode: nobody is trusted for being on loopback."""

import asyncio
import json
import urllib.error
import urllib.request

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

import jarvis_core.server as server_mod
from jarvis_core.assistant import Assistant
from jarvis_core.backends import build_engines
from jarvis_core.config import DEFAULT_ALLOWED_ORIGINS
from jarvis_core.events import EventHub
from jarvis_core.server import CoreServer

from .conftest import fast_config

TOKEN = "k" * 32
PUBLIC = "https://demo-words.trycloudflare.com"


def hello(token=None):
    payload = {"client": "x", "protocol_version": "1.1"}
    if token:
        payload["auth"] = {"token": token}
    return json.dumps({"type": "hello", "id": "u-1", "ts": 1, "payload": payload})


@pytest.fixture
async def make(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "AUTH_FAIL_DELAY_S", 0.01)
    (tmp_path / "index.html").write_text("<p>ui</p>", encoding="utf-8")
    made = []

    async def factory(tunnel=True):
        cfg = fast_config()
        hub = EventHub()
        a = Assistant(cfg, build_engines(cfg), hub)
        await a.start()
        srv = CoreServer(a, hub, "127.0.0.1", 0, (*DEFAULT_ALLOWED_ORIGINS, PUBLIC),
                         token=TOKEN if tunnel else None, tunnel_port=0 if tunnel else None, web_root=tmp_path)
        await srv.start()
        made.append((srv, a))
        return srv

    yield factory
    for srv, a in made:
        await srv.close()
        await a.aclose()


async def first_reply(url, token, **kw):
    async with connect(url, proxy=None, **kw) as ws:
        await ws.send(hello(token))
        reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if reply["type"] == "error":
            with pytest.raises(ConnectionClosed) as e:
                await asyncio.wait_for(ws.recv(), 5)
            assert e.value.rcvd.code == 4003
        return reply


def urls(srv):
    return f"ws://127.0.0.1:{srv.tunnel_port}/ws", f"ws://127.0.0.1:{srv.port}"


async def test_loopback_needs_the_token_on_both_ports(make):
    srv = await make()
    for url in urls(srv):
        for token in (None, "wrong"):
            assert (await first_reply(url, token))["payload"]["code"] == "unauthorized"
        assert (await first_reply(url, TOKEN))["type"] in ("hello",)


async def test_tunnel_origin_and_static_files(make):
    srv = await make()
    assert (await first_reply(urls(srv)[0], TOKEN, origin=PUBLIC))["type"] == "hello"
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{srv.tunnel_port}"

    def get(path):
        try:
            return op.open(base + path, timeout=5).read()
        except urllib.error.HTTPError as e:
            return e.code

    assert await asyncio.to_thread(get, "/") == b"<p>ui</p>"
    for path in ("/../conftest.py", "/%2e%2e/x", "/..%5cx", "/ws", "/nope"):
        assert await asyncio.to_thread(get, path) == 404


@pytest.mark.parametrize("header", ["CF-Connecting-IP", "X-Forwarded-For", "Cf-Ray"])
async def test_proxy_headers_are_never_trusted_even_without_tunnel_mode(make, header):
    srv = await make(tunnel=False)
    url = f"ws://127.0.0.1:{srv.port}"
    reply = await first_reply(url, TOKEN, additional_headers={header: "203.0.113.9"})
    assert reply["payload"]["code"] == "unauthorized"
    async with connect(url, proxy=None) as ws:  # the plain desktop client is unaffected
        assert json.loads(await ws.recv())["type"] == "hello"


async def test_lockout_is_per_forwarded_address(make):
    srv = await make()
    url = urls(srv)[0]
    attacker = {"CF-Connecting-IP": "203.0.113.9"}
    for _ in range(server_mod.AUTH_MAX_FAILURES):
        await first_reply(url, "wrong", additional_headers=attacker)
    assert (await first_reply(url, TOKEN, additional_headers=attacker))["type"] == "error"
    assert (await first_reply(url, TOKEN, additional_headers={"CF-Connecting-IP": "198.51.100.2"}))["type"] == "hello"


def test_tunnel_mode_requires_a_token():
    with pytest.raises(ValueError):
        CoreServer(None, EventHub(), "127.0.0.1", 0, (), tunnel_port=0)
