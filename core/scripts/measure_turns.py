"""Measure end-to-end turn latency through jarvis-core, exactly as the UI experiences it.

    python scripts/measure_turns.py [--url ws://127.0.0.1:8765] [--turns N]

Sends a fixed set of user.text messages one after another (a realistic conversation, so the
history and llama-server's prefix cache are exercised) and reports per turn, measured from the
moment user.text is sent:
  ttft      first assistant.delta (time to first token)
  speaking  state -> speaking (first TTS audio started; mock TTS unless configured)
  done      assistant.done (full text)
  idle      back to idle (speech finished)
Prints a JSON summary at the end. For llama-server's own prompt/eval timings, see its log
(<data dir>/logs/*-llama-server.log, lines with "print_timing").
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time

from websockets.asyncio.client import connect

PROMPTS = [
    "Hello JARVIS. Introduce yourself in one sentence.",
    "What can you help me with right now?",
    "What did I ask you first?",
    "Give me one quick tip for staying focused while studying.",
    "What day is it today?",
]


async def turn(ws, text: str, n: int) -> dict:
    t0 = time.perf_counter()
    marks: dict = {}
    reply = ""
    await ws.send(json.dumps({"type": "user.text", "id": f"m-{n}", "ts": int(time.time() * 1000),
                              "payload": {"text": text}}))
    async for raw in ws:
        m = json.loads(raw)
        t = round(time.perf_counter() - t0, 3)
        ty, p = m["type"], m["payload"]
        if ty == "assistant.delta":
            marks.setdefault("ttft", t)
            reply += p["text"]
        elif ty == "assistant.done":
            marks["done"] = t
            marks["finish_reason"] = p.get("finish_reason")
        elif ty == "state.changed":
            marks.setdefault(p["state"], t)
            if p["state"] == "idle" and "thinking" in marks:
                break
        elif ty == "error":
            marks["error"] = p
    marks["prompt"] = text
    marks["reply"] = reply
    marks["reply_chars"] = len(reply)
    return marks


async def voice_turn(ws, n: int) -> dict:
    """Push-to-talk turn. Meant for [audio] input = "wav:<file>": capture ends at end of file.
    Times are measured from the end of capture (state -> thinking), i.e. 'user stopped talking'."""
    t_start = time.perf_counter()
    marks: dict = {}
    reply = ""
    t0 = None
    await ws.send(json.dumps({"type": "ptt.start", "id": f"v-{n}", "ts": int(time.time() * 1000), "payload": {}}))
    async for raw in ws:
        m = json.loads(raw)
        now = time.perf_counter()
        ty, p = m["type"], m["payload"]
        if ty == "state.changed" and p["state"] == "thinking" and t0 is None:
            t0 = now
            marks["capture_s"] = round(now - t_start, 3)
        rel = round(now - (t0 or now), 3)
        if ty == "transcript.final":
            marks["transcript"] = rel
            marks["text_heard"] = p["text"]
        elif ty == "assistant.delta":
            marks.setdefault("ttft", rel)
            reply += p["text"]
        elif ty == "assistant.done":
            marks["done"] = rel
        elif ty == "state.changed":
            marks.setdefault(p["state"], rel)
            if p["state"] == "idle" and t0 is not None:
                break
        elif ty == "error":
            marks["error"] = p
            if p.get("code") in ("audio_error", "stt_error"):
                break
    marks["reply"] = reply
    marks["reply_chars"] = len(reply)
    return marks


async def main(a) -> None:
    async with connect(a.url, proxy=None) as ws:
        await ws.send(json.dumps({"type": "hello", "id": "m-0", "ts": 0,
                                  "payload": {"client": "measure_turns", "protocol_version": "1.0"}}))
        hello = json.loads(await ws.recv())
        await ws.recv()  # state snapshot
        print("backends:", hello["payload"].get("backends"))
        if a.voice:
            vres = []
            for i in range(a.voice):
                r = await voice_turn(ws, i + 1)
                vres.append(r)
                print(f"[voice {i+1}] capture {r.get('capture_s')} s | after end of speech: transcript "
                      f"{r.get('transcript')} s, ttft {r.get('ttft')} s, speaking {r.get('speaking')} s, "
                      f"idle {r.get('idle')} s")
                print(f"     heard: {r.get('text_heard')!r}\n     A: {r['reply'][:300]}")
                if "error" in r:
                    print("     ERROR:", r["error"])
            print(json.dumps([{k: v for k, v in r.items() if k != "reply"} for r in vres], indent=2))
            return
        results = []
        for i, prompt in enumerate(PROMPTS[: a.turns]):
            r = await turn(ws, prompt, i + 1)
            results.append(r)
            print(f"[{i+1}] ttft {r.get('ttft')} s | speaking {r.get('speaking')} s | done {r.get('done')} s | "
                  f"idle {r.get('idle')} s | {r['reply_chars']} chars")
            print(f"     Q: {prompt}\n     A: {r['reply'][:300]}")
            if "error" in r:
                print("     ERROR:", r["error"])
    ttfts = [r["ttft"] for r in results if "ttft" in r]
    summary = {
        "turns": len(results),
        "ttft_s": {"median": statistics.median(ttfts), "min": min(ttfts), "max": max(ttfts)} if ttfts else None,
        "first_turn_ttft_s": results[0].get("ttft") if results else None,
        "speaking_s_median": statistics.median([r["speaking"] for r in results if "speaking" in r] or [0]),
        "results": [{k: v for k, v in r.items() if k != "reply"} for r in results],
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8765")
    ap.add_argument("--turns", type=int, default=len(PROMPTS))
    ap.add_argument("--voice", type=int, default=0, help="N push-to-talk turns instead (use a wav: input)")
    asyncio.run(main(ap.parse_args()))
