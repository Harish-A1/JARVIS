"""Phone app audio: mic frames in, speech frames out, only for the client that asked."""

import asyncio
import json
from array import array

import pytest
from websockets.asyncio.client import connect

from jarvis_core.backends.remote import RemoteAudioInput, RemoteAudioOutput
from jarvis_core.audio import AudioChunk

from .test_lan import LAN_ORIGIN, TOKEN, make_server, msg  # noqa: F401  (fixture)

PCM = array("h", [8000, -8000] * 800).tobytes()  # 0.1 s at 16 kHz


def hello(token=TOKEN):
    payload = {"client": "app", "protocol_version": "1.1", "capabilities": ["audio_stream"]}
    if token:
        payload["auth"] = {"token": token}
    return msg("hello", payload)


async def collect(ws, until_idle=True):
    events, audio, busy = [], 0, False
    while True:
        frame = await asyncio.wait_for(ws.recv(), 10)
        if isinstance(frame, bytes):
            audio += len(frame)
            continue
        m = json.loads(frame)
        events.append(m)
        if m["type"] == "state.changed":
            if m["payload"]["state"] != "idle":
                busy = True
            elif busy:
                return events, audio


async def greet(ws, remote):
    first = json.loads(await asyncio.wait_for(ws.recv(), 5)) if not remote else None
    await ws.send(hello() if remote else hello(None))
    if remote:
        first = json.loads(await asyncio.wait_for(ws.recv(), 5))
    await ws.recv()  # snapshot
    return first


@pytest.mark.parametrize("remote", [True, False], ids=["lan", "port-forward"])
async def test_voice_turn_uses_the_clients_mic_and_speaker(make_server, remote):
    srv, engines = await make_server(remote=remote)
    engines.audio_in = Deaf()
    async with connect(srv.url, proxy=None, origin=LAN_ORIGIN) as ws:
        greeting = await greet(ws, remote)
        assert {"ptt", "tts", "audio_stream"} <= set(greeting["payload"]["capabilities"])
        await ws.send(msg("ptt.start"))
        for _ in range(6):
            await ws.send(PCM)
        await ws.send(msg("ptt.stop"))
        events, audio = await collect(ws)
    types = [m["type"] for m in events]
    assert {"transcript.final", "assistant.done", "audio.start", "audio.end", "audio.level"} <= set(types)
    assert audio > 10_000
    assert next(m for m in events if m["type"] == "transcript.final")["payload"]["text"]
    assert engines.audio_out.calls == 0  # PC speaker untouched


class Deaf:
    name = "no-mic"

    def available(self):
        return False

    def capture(self, stop):
        raise AssertionError("the PC microphone must not be used for a phone turn")

    async def aclose(self):
        pass


async def test_text_turn_speech_goes_to_the_phone_only(make_server):
    srv, engines = await make_server()
    async with connect(srv.url, proxy=None, origin=LAN_ORIGIN) as ws, connect(srv.url, proxy=None) as other:
        await greet(ws, True)
        await other.send(msg("hello", {"client": "browser", "protocol_version": "1.1", "auth": {"token": TOKEN}}))
        text_only = json.loads(await other.recv())["payload"]["capabilities"]
        assert "ptt" not in text_only and "tts" not in text_only
        await other.recv()
        await ws.send(msg("user.text", {"text": "hi"}))
        _, audio = await collect(ws)
        other_events, other_audio = await collect(other)
    assert audio > 0 and other_audio == 0
    assert "audio.start" not in [m["type"] for m in other_events]
    assert engines.audio_out.calls == 0


async def test_audio_frames_before_pairing_are_refused(make_server):
    srv, _ = await make_server()
    async with connect(srv.url, proxy=None, origin=LAN_ORIGIN) as ws:
        await ws.send(PCM)
        reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
        assert reply["payload"]["code"] == "unauthorized"
    assert srv.assistant.state.value == "idle"


async def test_remote_input_keeps_early_frames_and_ends_on_stop():
    mic = RemoteAudioInput()
    assert mic.feed(PCM) is False  # not recording
    mic.open()
    mic.feed(PCM)
    mic.feed(PCM + b"x")
    stop = asyncio.Event()
    stop.set()
    got = [c async for c in mic.capture(stop)]
    assert [c.pcm for c in got] == [PCM, PCM] and mic.feed(PCM) is False


async def test_abort_tells_the_client_to_drop_audio():
    sent = []
    out = RemoteAudioOutput(sent.append)
    await out.play(AudioChunk(PCM, 16000), lambda _: None)
    out.abort()
    assert sent[0][0] == "audio.start" and sent[-1] == ("audio.end", {"cancelled": True})
