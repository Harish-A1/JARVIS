"""TTS benchmark: Kokoro-82M v1.0 via sherpa-onnx (int8 vs fp32).

    python -I bench/tts/run_tts.py --variants fp32 --threads 2,4 --runs 3 --wav-dir <artifact dir>

Metrics per variant/thread count:
  * load_s           model load time
  * ttfa_s           time-to-first-audio for ONE sentence (callback fires when the
                     first chunk of samples is ready; Kokoro is not intra-sentence
                     streaming, so this is the synthesis time of that sentence)
  * rtf              synthesis time / audio duration on a 3-sentence reply
  * peak_rss_mb      peak working set of this process
Saves one WAV of the same sample sentence per variant (and voice) to --wav-dir.
Run one variant per process so peak RAM is not carried over between variants.
Results: docs/benchmarks/results/tts.jsonl
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np
import sherpa_onnx
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.hw import DATA_ROOT, PeakMem, append_jsonl, median, wait_for_quiet  # noqa: E402

TTS_DIR = DATA_ROOT / "models" / "tts"
VARIANTS = {"int8": TTS_DIR / "kokoro-int8-multi-lang-v1_0" / "model.int8.onnx",
            "fp32": TTS_DIR / "kokoro-multi-lang-v1_0" / "model.onnx"}
VOICES = {"af_heart": 3, "bm_george": 26}  # sherpa-onnx kokoro-multi-lang-v1_0 speaker ids

SAMPLE = "Good evening. All systems are online, and your first meeting starts in twenty minutes."
REPLY = ("Sure. A simple way to stay focused is to work in short blocks of about twenty five minutes, "
         "then take a five minute break. Keep your phone in another room while you work. "
         "And try to plan the three most important tasks the evening before.")


def make_tts(model_file: Path, threads: int, debug: bool = False):
    m = model_file.parent
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                model=str(model_file),
                voices=str(m / "voices.bin"),
                tokens=str(m / "tokens.txt"),
                data_dir=str(m / "espeak-ng-data"),
                # US first, GB fills gaps (e.g. "minutes" is missing from the US list);
                # words in neither are SKIPPED by sherpa-onnx 2.0.4 (no espeak fallback)
                lexicon=f"{m / 'lexicon-us-en.txt'},{m / 'lexicon-gb-en.txt'},{m / 'lexicon-zh.txt'}",
                lang="en-us",
            ),
            num_threads=threads,
            provider="cpu",
            debug=debug,
        ),
        max_num_sentences=1,
    )
    return sherpa_onnx.OfflineTts(cfg)


def synth(tts, text: str, sid: int):
    t0 = time.perf_counter()
    first = []

    def cb(samples, progress):  # called as each sentence chunk is ready
        if not first:
            first.append(time.perf_counter() - t0)
        return 1  # continue

    audio = tts.generate(text, sid=sid, speed=1.0, callback=cb)
    total = time.perf_counter() - t0
    samples = np.asarray(audio.samples, dtype=np.float32)
    return samples, audio.sample_rate, (first[0] if first else total), total


def bench(variant: str, threads: int, runs: int, wav_dir: Path | None) -> dict:
    cond = wait_for_quiet(label=f"tts kokoro-{variant} t{threads}")
    with PeakMem() as pm:
        t0 = time.perf_counter()
        tts = make_tts(VARIANTS[variant], threads)
        load_s = time.perf_counter() - t0
        synth(tts, "Warm up.", VOICES["af_heart"])
        ttfa, rtfs, sent_rtf = [], [], []
        for _ in range(runs):
            s, sr, first, total = synth(tts, SAMPLE, VOICES["af_heart"])
            ttfa.append(first)
            sent_rtf.append(total / (len(s) / sr))
            r, sr2, _, total2 = synth(tts, REPLY, VOICES["af_heart"])
            rtfs.append(total2 / (len(r) / sr2))
        if wav_dir:
            wav_dir.mkdir(parents=True, exist_ok=True)
            for vname, sid in VOICES.items():
                s, sr, _, _ = synth(tts, SAMPLE, sid)
                sf.write(wav_dir / f"tts_kokoro-{variant}_{vname}.wav", s, sr, subtype="PCM_16")
    return {"engine": f"kokoro-82M-v1.0-{variant}", "threads": threads, "conditions": cond,
            "load_s": round(load_s, 2), "ttfa_s": median(ttfa), "sentence_rtf": median(sent_rtf),
            "sentence_audio_s": round(len(s) / sr, 2), "reply_rtf": median(rtfs),
            "peak_rss_mb": pm.peak_mb, "sample_rate": sr,
            "model_mb": round(VARIANTS[variant].stat().st_size / 2**20, 1)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--variants", default="fp32")
    ap.add_argument("--threads", default="2,4")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--wav-dir", default=None)
    a = ap.parse_args()
    for v in a.variants.split(","):
        for i, t in enumerate(int(x) for x in a.threads.split(",")):
            r = bench(v, t, a.runs, Path(a.wav_dir) if (a.wav_dir and i == 0) else None)
            print({k: r[k] for k in ("engine", "threads", "load_s", "ttfa_s", "sentence_rtf", "reply_rtf",
                                     "peak_rss_mb")}, "noisy=", r["conditions"]["noisy"], flush=True)
            r["sherpa_onnx"] = sherpa_onnx.__version__
            r["sample_sentence"] = SAMPLE
            append_jsonl("tts", r)


if __name__ == "__main__":
    main()
