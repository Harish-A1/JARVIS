"""Check the real speech engines on their own, with the same classes and config as the core.

    python scripts/try_voice.py stt <file.wav>            # Parakeet transcript + timing
    python scripts/try_voice.py tts "Good evening." [--play] [--out out.wav]
    python scripts/try_voice.py devices                    # list audio devices

Model paths, voice and threads come from config/jarvis.toml ([stt], [tts]), even if the core is
configured to use mocks. Prints load time, processing time, real-time factor and process RAM.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import wave
from pathlib import Path

from jarvis_core.audio import AudioChunk
from jarvis_core.config import load_config


def rss_mb() -> float:
    try:
        import psutil

        return psutil.Process(os.getpid()).memory_info().rss / 2**20
    except ImportError:
        return float("nan")


def read_wav(path: Path) -> AudioChunk:
    import numpy as np

    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            sys.exit("only 16-bit PCM WAV is supported")
        ch, rate = w.getnchannels(), w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1).astype(np.int16)
    return AudioChunk(data.tobytes(), rate)


async def do_stt(cfg, wav: Path) -> None:
    from jarvis_core.backends.sherpa import ParakeetSTT

    stt = ParakeetSTT(cfg.stt_model_dir, cfg.vad_model, cfg.stt_threads)
    m0, t0 = rss_mb(), time.perf_counter()
    await stt.start()
    print(f"load: {time.perf_counter() - t0:.1f} s, RSS +{rss_mb() - m0:.0f} MB (now {rss_mb():.0f} MB)")
    clip = read_wav(wav)
    stream = stt.create_stream()
    await stream.accept(clip)
    t0 = time.perf_counter()
    text = await stream.finalize()
    dt = time.perf_counter() - t0
    print(f"audio {clip.duration:.2f} s -> decoded in {dt:.2f} s (RTF {dt / clip.duration:.3f}), "
          f"{cfg.stt_threads} threads, peak-ish RSS {rss_mb():.0f} MB")
    print(f"transcript: {text!r}")


async def do_tts(cfg, text: str, play: bool, out: Path | None) -> None:
    from jarvis_core.backends.sherpa import KokoroTTS

    tts = KokoroTTS(cfg.tts_model_dir, cfg.tts_voice, cfg.tts_speed, cfg.tts_threads)
    m0, t0 = rss_mb(), time.perf_counter()
    await tts.start()
    print(f"load: {time.perf_counter() - t0:.1f} s, RSS +{rss_mb() - m0:.0f} MB (now {rss_mb():.0f} MB)")
    t0 = time.perf_counter()
    chunks = [c async for c in tts.synthesize(text)]
    dt = time.perf_counter() - t0
    dur = sum(c.duration for c in chunks)
    print(f"{dur:.2f} s of audio in {dt:.2f} s (RTF {dt / dur:.2f}), voice {cfg.tts_voice}, {cfg.tts_threads} threads")
    if out:
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(chunks[0].sample_rate)
            w.writeframes(b"".join(c.pcm for c in chunks))
        print(f"wrote {out}")
    if play:
        from jarvis_core.backends.sounddev import SoundDeviceOutput

        spk = SoundDeviceOutput("default" if cfg.audio_out == "mock" else cfg.audio_out)
        await spk.start()
        levels = []
        for c in chunks:
            await spk.play(c, levels.append)
        await spk.drain()
        await spk.aclose()
        print(f"played; {len(levels)} level updates, peak rms {max(levels, default=0):.3f}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stt")
    s.add_argument("wav", type=Path)
    t = sub.add_parser("tts")
    t.add_argument("text")
    t.add_argument("--play", action="store_true", help="play through the default output device")
    t.add_argument("--out", type=Path, help="write a WAV file")
    t.add_argument("--voice")
    sub.add_parser("devices")
    a = ap.parse_args()
    cfg = load_config(a.config)
    if a.cmd == "devices":
        import sounddevice as sd

        print(sd.query_devices())
        return 0
    if a.cmd == "stt":
        asyncio.run(do_stt(cfg, a.wav))
    else:
        if a.voice:
            cfg.tts_voice = a.voice
        asyncio.run(do_tts(cfg, a.text, a.play, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
