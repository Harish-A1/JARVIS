"""WebSocket server implementing protocol v1 (protocol/README.md) on top of :class:`Assistant`."""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import http
import logging
from typing import Any

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from .assistant import Assistant
from .events import EventHub
from .protocol import (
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
        self.queue: asyncio.Queue[Message | None] = asyncio.Queue(CLIENT_QUEUE_SIZE)
        self.name: str | None = None
        self.dropped_levels = 0

    def offer(self, msg: Message) -> None:
        try:
            self.queue.put_nowait(msg)
        except asyncio.QueueFull:
            if msg.type == "audio.level":
                self.dropped_levels += 1  # cosmetic data: drop rather than buffer
                return
            log.warning("client %s is not keeping up; disconnecting", self.ws.remote_address)
            self.queue = asyncio.Queue(1)
            self.queue.put_nowait(None)


class CoreServer:
    def __init__(self, assistant: Assistant, hub: EventHub, host: str, port: int, allowed_origins: tuple[str, ...]):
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
        self._server = await serve(
            self._handle,
            self.host,
            self.port,
            process_request=self._check_origin,
            max_size=MAX_FRAME_BYTES,
            ping_interval=20,
            ping_timeout=20,
        )
        sock = next(iter(self._server.sockets))
        self.port = sock.getsockname()[1]
        log.info("listening on ws://%s:%d", self.host, self.port)

    async def close(self) -> None:
        self._unsubscribe()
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

    def _broadcast(self, msg: Message) -> None:
        for client in list(self.clients):
            client.offer(msg)

    async def _handle(self, ws: ServerConnection) -> None:
        client = _Client(ws)
        log.info("client connected: %s", ws.remote_address)
        # Greeting goes first, then a state snapshot, then live events.
        client.offer(self.hub.make("hello", self.assistant.hello_payload()))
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
                await client.ws.send(encode(msg))
        except ConnectionClosed:
            return
        await client.ws.close(1008, "client too slow")

    async def _send_error(self, client: _Client, code: str, message: str, **extra: Any) -> None:
        payload = {"code": str(code), "message": message, **{k: v for k, v in extra.items() if v is not None}}
        client.offer(self.hub.make("error", payload))

    async def _on_frame(self, client: _Client, raw: str | bytes) -> bool:
        """Handle one incoming frame. Returns False to close the connection."""
        try:
            msg = decode(raw, "ui_to_core")
        except ProtocolError as e:
            log.info("protocol error from %s: %s", client.ws.remote_address, e.message)
            await self._send_error(client, e.code, e.message, ref_id=e.ref_id)
            return True

        if msg.type == "hello":
            client.name = msg.payload["client"]
            theirs = msg.payload["protocol_version"]
            if major_of(theirs) != PROTOCOL_MAJOR:
                text = f"client speaks protocol {theirs}, core speaks {PROTOCOL_VERSION}"
                client.offer(self.hub.make("error", {
                    "code": ErrorCode.UNSUPPORTED_VERSION.value, "message": text, "fatal": True, "ref_id": msg.id,
                }))
                await self._drain(client)
                await client.ws.close(CLOSE_UNSUPPORTED_VERSION, "unsupported protocol version")
                return False
            log.info("hello from %s (protocol %s)", client.name, theirs)
            return True

        await self.assistant.handle(msg)
        return True

    @staticmethod
    async def _drain(client: _Client, timeout: float = 1.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not client.queue.empty() and loop.time() < deadline:
            await asyncio.sleep(0.01)
