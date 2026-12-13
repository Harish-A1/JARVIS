"""WebSocket server implementing protocol v1 (protocol/README.md) on top of :class:`Assistant`."""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import http
import ipaddress
import logging
import mimetypes
import urllib.parse
from pathlib import Path
from typing import Any

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from .assistant import Assistant, ClientAudio
from .backends.remote import RemoteAudioInput, RemoteAudioOutput
from .events import EventHub
from .lan import token_matches
from .protocol import (
    CLOSE_UNAUTHORIZED,
    CLOSE_UNSUPPORTED_VERSION,
    PROTOCOL_MAJOR,
    PROTOCOL_VERSION,
    ErrorCode,
    Message,
    ProtocolError,
    decode,
    encode,
    major_of,
)

log = logging.getLogger(__name__)

MAX_FRAME_BYTES = 1 << 20
CLIENT_QUEUE_SIZE = 512
AUTH_TIMEOUT_S = 10.0
AUTH_FAIL_DELAY_S = 1.0
AUTH_MAX_FAILURES = 10  # per client address and minute...
AUTH_LOCKOUT_S = 300.0  # ...then every attempt from it is refused for this long
PROXY_HEADERS = ("CF-Connecting-IP", "X-Forwarded-For", "Cf-Ray")


def origin_allowed(origin: str | None, allowed: tuple[str, ...]) -> bool:
    """A missing Origin (native/non-browser client) is allowed; browser origins must match the
    allow-list. ``http://localhost:*`` matches any port (and only a port)."""
    if origin is None:
        return True
    origin = origin.lower()
    for pattern in allowed:
        pattern = pattern.lower()
        if pattern.endswith(":*"):
            base = pattern[:-2]
            if origin == base or (origin.startswith(base + ":") and origin[len(base) + 1 :].isdigit()):
                return True
        elif "*" not in pattern and origin == pattern:
            return True
        elif "*" in pattern and fnmatch.fnmatchcase(origin, pattern):
            return True
    return False


class _Client:
    def __init__(self, ws: ServerConnection):
        self.ws = ws
        self.queue: asyncio.Queue[Message | bytes | None] = asyncio.Queue(CLIENT_QUEUE_SIZE)
        self.audio: ClientAudio | None = None  # set when the client streams its own mic/speaker
        self.gone = False
        self.name: str | None = None
        self.dropped_levels = 0
        self.remote = False  # paired device on the LAN (not loopback)

    def offer(self, msg: Message | bytes) -> None:
        if self.gone:
            return
        try:
            self.queue.put_nowait(msg)
        except asyncio.QueueFull:
            if isinstance(msg, Message) and msg.type == "audio.level":
                self.dropped_levels += 1  # cosmetic data: drop rather than buffer
                return
            log.warning("client %s is not keeping up; disconnecting", self.ws.remote_address)
            self.queue = asyncio.Queue(1)
            self.queue.put_nowait(None)


class CoreServer:
    def __init__(self, assistant: Assistant, hub: EventHub, host: str, port: int, allowed_origins: tuple[str, ...],
                 lan_host: str | None = None, token: str | None = None,
                 tunnel_port: int | None = None, web_root: Path | None = None):
        """``tunnel_port``: internet mode. UI files and the WebSocket (``/ws``) are also served on
        that loopback port for a tunnel to forward to, and every client must present the token."""
        if (lan_host or tunnel_port is not None) and not token:
            raise ValueError("LAN access requires a pairing token")
        self.lan_host = lan_host
        self.token = token
        self.tunnel_port = tunnel_port
        self.web_root = web_root
        self._tunnel_server: Server | None = None
        self._failures: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}
        self.assistant = assistant
        self.hub = hub
        self.host = host
        self.port = port
        self.allowed_origins = allowed_origins
        self.clients: set[_Client] = set()
        self._server: Server | None = None
        self._unsubscribe = hub.subscribe(self._broadcast)

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        hosts = [self.host, self.lan_host] if self.lan_host and self.lan_host != self.host else self.host
        self._server = await serve(
            self._handle,
            hosts,
            self.port,
            process_request=self._check_origin,
            max_size=MAX_FRAME_BYTES,
            ping_interval=20,
            ping_timeout=20,
        )
        sock = next(iter(self._server.sockets))
        self.port = sock.getsockname()[1]
        if self.tunnel_port is not None:
            self._tunnel_server = await serve(
                self._handle, "127.0.0.1", self.tunnel_port, process_request=self._tunnel_request,
                max_size=MAX_FRAME_BYTES, ping_interval=20, ping_timeout=20,
            )
            self.tunnel_port = next(iter(self._tunnel_server.sockets)).getsockname()[1]
            log.info("tunnel endpoint on 127.0.0.1:%d; every client needs the pairing token", self.tunnel_port)
        log.info("listening on ws://%s:%d", self.host, self.port)
        if self.lan_host:
            log.info("LAN access on: ws://%s:%d (pairing token required)", self.lan_host, self.port)

    async def close(self) -> None:
        self._unsubscribe()
        if self._tunnel_server is not None:
            self._tunnel_server.close()
            await self._tunnel_server.wait_closed()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def serve_forever(self) -> None:
        assert self._server is not None
        await self._server.serve_forever()

    # ------------------------------------------------------------------ connection handling

    def _check_origin(self, connection: ServerConnection, request: Request) -> Response | None:
        origin = request.headers.get("Origin")
        if not origin_allowed(origin, self.allowed_origins):
            log.warning("rejected WebSocket handshake from origin %r", origin)
            return connection.respond(http.HTTPStatus.FORBIDDEN, "Origin not allowed\n")
        return None

    def _tunnel_request(self, connection: ServerConnection, request: Request) -> Response | None:
        """The one public port: WebSocket upgrades on /ws, read-only UI files for everything else."""
        path = urllib.parse.unquote(request.path.split("?", 1)[0].split("#", 1)[0])
        if request.headers.get("Upgrade", "").lower() == "websocket":
            if path != "/ws":
                return connection.respond(http.HTTPStatus.NOT_FOUND, "not found\n")
            return self._check_origin(connection, request)
        root = self.web_root.resolve() if self.web_root else None
        target = (root / (path.lstrip("/") or "index.html")).resolve() if root and "\\" not in path else None
        if target is None or not target.is_relative_to(root) or not target.is_file():
            return connection.respond(http.HTTPStatus.NOT_FOUND, "not found\n")
        body = target.read_bytes()
        kind = {".js": "text/javascript", ".css": "text/css", ".html": "text/html; charset=utf-8"}.get(
            target.suffix) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        headers = Headers([("Content-Type", kind), ("Content-Length", str(len(body))), ("Connection", "close"),
                           ("Cache-Control", "no-cache"), ("Referrer-Policy", "no-referrer"),
                           ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY")])
        return Response(200, "OK", headers, body)

    def _broadcast(self, msg: Message) -> None:
        for client in list(self.clients):
            client.offer(msg)

    @staticmethod
    def _peer(ws: ServerConnection) -> str:
        """Client address for logs and lockout: the proxy's report of it, else the socket's."""
        headers = ws.request.headers if ws.request else {}
        forwarded = headers.get("CF-Connecting-IP") or headers.get("X-Forwarded-For", "").split(",")[0]
        return forwarded.strip()[:64] or str(ws.remote_address[0])

    def _is_remote(self, ws: ServerConnection) -> bool:
        headers = ws.request.headers if ws.request else {}
        if any(h in headers for h in PROXY_HEADERS):
            return True  # came through a proxy or tunnel, even though the socket is local
        if self.tunnel_port is not None and ws.local_address and ws.local_address[1] == self.tunnel_port:
            return True
        if self.lan_host is None:
            return False
        try:
            return not ipaddress.ip_address(ws.remote_address[0]).is_loopback
        except (ValueError, TypeError, IndexError):
            return True

    async def _authenticate(self, client: _Client) -> bool:
        """A remote client's first frame must be a hello with the pairing token. Until then it
        receives nothing and is not part of the broadcast."""
        ws = client.ws
        peer = self._peer(ws)
        loop = asyncio.get_running_loop()
        recent = [t for t in self._failures.get(peer, []) if loop.time() - t < 60]
        msg = None
        if loop.time() >= self._locked.get(peer, 0.0):
            try:
                msg = decode(await asyncio.wait_for(ws.recv(), AUTH_TIMEOUT_S), "ui_to_core")
            except (ProtocolError, TimeoutError):
                pass
            except ConnectionClosed:
                return False
            auth = msg.payload.get("auth") if msg is not None and msg.type == "hello" else None
            if auth and self.token and token_matches(self.token, auth["token"]):
                self._failures.pop(peer, None)
                client.name = msg.payload["client"]
                return await self._on_hello(client, msg)
            self._failures[peer] = [*recent, loop.time()]
            if len(self._failures[peer]) >= AUTH_MAX_FAILURES:
                self._locked[peer] = loop.time() + AUTH_LOCKOUT_S
                log.warning("too many failures from %s: locked out for %.0f s", peer, AUTH_LOCKOUT_S)
        log.warning("unauthorized client %s", peer)
        await asyncio.sleep(AUTH_FAIL_DELAY_S)
        with contextlib.suppress(ConnectionClosed):
            await ws.send(encode(self.hub.make("error", {
                "code": ErrorCode.UNAUTHORIZED.value, "message": "pairing code missing or wrong", "fatal": True,
            })))
        await ws.close(CLOSE_UNAUTHORIZED, "unauthorized")
        return False

    async def _on_hello(self, client: _Client, msg: Message) -> bool:
        client.name = msg.payload["client"]
        theirs = msg.payload["protocol_version"]
        if major_of(theirs) != PROTOCOL_MAJOR:
            text = f"client speaks protocol {theirs}, core speaks {PROTOCOL_VERSION}"
            error = self.hub.make("error", {
                "code": ErrorCode.UNSUPPORTED_VERSION.value, "message": text, "fatal": True, "ref_id": msg.id,
            })
            if client in self.clients:
                client.offer(error)
                await self._drain(client)
            else:
                await client.ws.send(encode(error))
            await client.ws.close(CLOSE_UNSUPPORTED_VERSION, "unsupported protocol version")
            return False
        if "audio_stream" in msg.payload.get("capabilities", []) and client.audio is None:
            def send(item, client=client):
                client.offer(item if isinstance(item, bytes) else self.hub.make(*item))

            client.audio = ClientAudio(RemoteAudioInput(), RemoteAudioOutput(send))
        log.info("hello from %s (protocol %s%s)", client.name, theirs, ", with audio" if client.audio else "")
        return True

    async def _handle(self, ws: ServerConnection) -> None:
        client = _Client(ws)
        client.remote = self._is_remote(ws)
        log.info("client connected: %s%s", self._peer(ws), " (remote)" if client.remote else "")
        # In tunnel mode even local clients must pair.
        if (client.remote or self.tunnel_port is not None) and not await self._authenticate(client):
            return
        # Greeting goes first, then a state snapshot, then live events.
        client.offer(self.hub.make("hello", self.assistant.hello_payload(
            text_only=client.remote and client.audio is None)))
        client.offer(self.hub.make("state.changed", self.assistant.snapshot_payload()))
        self.clients.add(client)
        sender = asyncio.create_task(self._sender(client))
        try:
            async for raw in ws:
                if not await self._on_frame(client, raw):
                    break
        except ConnectionClosed:
            pass
        finally:
            client.gone = True
            if client.audio is not None:
                client.audio.input.close()
                client.audio.output.closed = True
            self.clients.discard(client)
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sender
            if client.dropped_levels:
                log.info("dropped %d audio.level messages for slow client", client.dropped_levels)
            log.info("client disconnected: %s (%s)", ws.remote_address, client.name or "no hello")

    async def _sender(self, client: _Client) -> None:
        try:
            while (msg := await client.queue.get()) is not None:
                await client.ws.send(msg if isinstance(msg, bytes) else encode(msg))
        except ConnectionClosed:
            return
        await client.ws.close(1008, "client too slow")

    async def _send_error(self, client: _Client, code: str, message: str, **extra: Any) -> None:
        payload = {"code": str(code), "message": message, **{k: v for k, v in extra.items() if v is not None}}
        client.offer(self.hub.make("error", payload))

    async def _on_frame(self, client: _Client, raw: str | bytes) -> bool:
        """Handle one incoming frame. Returns False to close the connection."""
        if isinstance(raw, bytes) and client.audio is not None:
            client.audio.input.feed(raw)  # microphone audio; ignored unless push-to-talk is open
            return True
        try:
            msg = decode(raw, "ui_to_core")
        except ProtocolError as e:
            log.info("protocol error from %s: %s", client.ws.remote_address, e.message)
            await self._send_error(client, e.code, e.message, ref_id=e.ref_id)
            return True

        if msg.type == "hello":
            return await self._on_hello(client, msg)
        if client.remote and client.audio is None and msg.type in ("ptt.start", "ptt.stop"):
            # It would record from the PC's microphone, not the phone's.
            if msg.type == "ptt.start":
                await self._send_error(client, ErrorCode.INVALID_STATE, "voice needs the JARVIS app; "
                                       "type your message", ref_id=msg.id)
            return True

        if msg.type == "ptt.start" and client.audio is not None:
            client.audio.input.open()
        await self.assistant.handle(msg, remote=client.remote, client=client.audio)
        return True

    @staticmethod
    async def _drain(client: _Client, timeout: float = 1.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not client.queue.empty() and loop.time() < deadline:
            await asyncio.sleep(0.01)
