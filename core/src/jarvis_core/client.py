"""``jarvis-client``: a tiny terminal client for the core, for testing without the UI.

    jarvis-client "Hello JARVIS"        # send one message, print events until the turn ends
    jarvis-client --ptt 2.5             # hold push-to-talk for 2.5 s (mock/WAV input)
    jarvis-client                       # interactive: type lines; '/ptt' 'cancel' 'quit'
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from websockets.asyncio.client import ClientConnection, connect

from .protocol import PROTOCOL_VERSION, IdGenerator, encode, make

_ids = IdGenerator("u")


async def _send(ws: ClientConnection, mtype: str, payload: dict | None = None) -> None:
    await ws.send(encode(make(mtype, payload, id=_ids())))


def _show(msg: dict, show_levels: bool) -> None:
    t, p = msg["type"], msg["payload"]
    if t == "audio.level":
        if show_levels:
            bar = "#" * int(min(1.0, p["rms"] * 4) * 40)
            print(f"  [{p['source']:>3}] {bar}")
        return
    if t == "assistant.delta":
        print(p["text"], end="", flush=True)
        return
    if t == "assistant.done":
        print(f"\n<assistant.done finish_reason={p.get('finish_reason')}>")
        return
    print(f"<{t}> {json.dumps(p, ensure_ascii=False)}")


async def _until_idle(ws: ClientConnection, show_levels: bool, seen_busy: bool = False) -> None:
    async for raw in ws:
        msg = json.loads(raw)
        _show(msg, show_levels)
        if msg["type"] == "state.changed":
            state = msg["payload"]["state"]
            if state != "idle":
                seen_busy = True
            elif seen_busy:
                return


async def amain(a: argparse.Namespace) -> int:
    async with connect(a.url, proxy=None, max_size=1 << 20) as ws:
        await _send(ws, "hello", {"client": "jarvis-client/0.1", "protocol_version": PROTOCOL_VERSION})
        for _ in range(2):  # hello + state snapshot
            _show(json.loads(await ws.recv()), a.levels)

        if a.text:
            await _send(ws, "user.text", {"text": " ".join(a.text)})
            await _until_idle(ws, a.levels)
            return 0
        if a.ptt is not None:
            await _send(ws, "ptt.start")
            listener = asyncio.create_task(_until_idle(ws, a.levels))
            await asyncio.sleep(a.ptt)
            await _send(ws, "ptt.stop")
            await listener
            return 0

        print("Type a message (or /ptt <seconds>, cancel, quit).")
        printer = asyncio.create_task(_print_forever(ws, a.levels))
        loop = asyncio.get_running_loop()
        while True:
            raw_line = await loop.run_in_executor(None, sys.stdin.readline)
            line = raw_line.strip()
            if not raw_line or line == "quit":  # EOF or explicit quit
                break
            if not line:
                continue
            if line == "cancel":
                await _send(ws, "cancel")
            elif line.startswith("/ptt"):
                secs = float(line.split()[1]) if len(line.split()) > 1 else 2.0
                await _send(ws, "ptt.start")
                await asyncio.sleep(secs)
                await _send(ws, "ptt.stop")
            else:
                await _send(ws, "user.text", {"text": line})
        printer.cancel()
    return 0


async def _print_forever(ws: ClientConnection, show_levels: bool) -> None:
    async for raw in ws:
        _show(json.loads(raw), show_levels)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jarvis-client", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("text", nargs="*", help="message to send (omit for interactive mode)")
    p.add_argument("--url", default="ws://127.0.0.1:8765")
    p.add_argument("--ptt", type=float, metavar="SECONDS", help="simulate holding push-to-talk")
    p.add_argument("--levels", action="store_true", help="print audio.level bars")
    a = p.parse_args(argv)
    try:
        return asyncio.run(amain(a))
    except (OSError, ConnectionError) as e:
        print(f"cannot connect to {a.url}: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
