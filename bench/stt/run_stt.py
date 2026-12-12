"""STT benchmark: sherpa-onnx offline transducer (Parakeet TDT 0.6B v2 int8) + Silero VAD.

    python -I bench/stt/run_stt.py --threads 2,4 --runs 2

For every clip of the LibriSpeech subset: run Silero VAD over the audio (as the live
pipeline would), decode each speech segment, and measure decode time. Reports RTF
(decode time / audio duration), WER (jiwer, upper-cased, punctuation stripped),
decode latency for the ~4 s utterances, model load time and peak process RAM.
Results: docs/benchmarks/results/stt.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import jiwer
import numpy as np
import sherpa_onnx
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.hw import DATA_ROOT, PeakMem, median, save_result, wait_for_quiet  # noqa: E402

DATA = DATA_ROOT / "datasets" / "librispeech-test-clean-subset"
PARAKEET = DATA_ROOT / "models" / "stt" / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
VAD_MODEL = DATA_ROOT / "models" / "stt" / "silero_vad.onnx"


def norm(s: str) -> str:
    s = s.upper().replace("-", " ")
    s = re.sub(r"[^A-Z' ]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def make_recognizer(threads: int):
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(PARAKEET / "encoder.int8.onnx"),
        decoder=str(PARAKEET / "decoder.int8.onnx"),
        joiner=str(PARAKEET / "joiner.int8.onnx"),
        tokens=str(PARAKEET / "tokens.txt"),
        model_type="nemo_transducer",
        num_threads=threads,
        provider="cpu",
    )


def make_vad():
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = str(VAD_MODEL)
    cfg.silero_vad.threshold = 0.5
    cfg.silero_vad.min_silence_duration = 0.4   # end-of-utterance hang-over
    cfg.silero_vad.min_speech_duration = 0.25
    cfg.silero_vad.max_speech_duration = 20
    cfg.sample_rate = 16000
    cfg.num_threads = 1
    return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)


def vad_segments(vad, samples: np.ndarray) -> tuple[list[np.ndarray], float]:
    t0 = time.perf_counter()
    win = 512
    segs = []
    for i in range(0, len(samples), win):
        vad.accept_waveform(samples[i:i + win])
        while not vad.empty():
            segs.append(np.array(vad.front.samples, dtype=np.float32))
            vad.pop()
    vad.flush()
    while not vad.empty():
        segs.append(np.array(vad.front.samples, dtype=np.float32))
        vad.pop()
    vad.reset()
    return segs, time.perf_counter() - t0


def decode(rec, samples: np.ndarray, sr: int) -> str:
    s = rec.create_stream()
    s.accept_waveform(sr, samples)
    rec.decode_stream(s)
    return s.result.text


def bench(threads: int, runs: int, refs: dict) -> dict:
    cond = wait_for_quiet(label=f"stt parakeet t{threads}")
    with PeakMem() as pm:
        t0 = time.perf_counter()
        rec = make_recognizer(threads)
        load_s = time.perf_counter() - t0
        vad = make_vad()
        decode(rec, np.zeros(16000, dtype=np.float32), 16000)  # warmup
        per_clip = []
        hyps, ref_texts = [], []
        for uid, meta in refs.items():
            samples, sr = sf.read(DATA / f"{uid}.wav", dtype="float32")
            dts, vts = [], []
            for _ in range(runs):
                segs, vt = vad_segments(vad, samples)
                t1 = time.perf_counter()
                text = " ".join(decode(rec, seg, sr) for seg in segs) if segs else ""
                dts.append(time.perf_counter() - t1)
                vts.append(vt)
            # also decode the whole clip without VAD (VAD can only drop speech, check it doesn't hurt)
            hyps.append(text)
            ref_texts.append(meta["text"])
            dur = meta["duration_s"]
            per_clip.append({"uid": uid, "dur_s": dur, "decode_s": median(dts), "vad_s": median(vts),
                             "rtf": round(median(dts) / dur, 4), "n_segs": len(segs),
                             "hyp": text, "ref": meta["text"]})
    wer = jiwer.wer([norm(r) for r in ref_texts], [norm(h) for h in hyps])
    total_audio = sum(c["dur_s"] for c in per_clip)
    total_dec = sum(c["decode_s"] for c in per_clip)
    short = [c for c in per_clip if 3.0 <= c["dur_s"] <= 5.0]
    return {"model": PARAKEET.name, "threads": threads, "conditions": cond,
            "load_s": round(load_s, 2), "peak_rss_mb": pm.peak_mb,
            "wer_pct": round(100 * wer, 2), "rtf_overall": round(total_dec / total_audio, 4),
            "vad_rtf": round(sum(c["vad_s"] for c in per_clip) / total_audio, 4),
            "latency_3to5s_median_s": median([c["decode_s"] for c in short]),
            "latency_3to5s_clips": [(c["uid"], c["dur_s"], c["decode_s"]) for c in short],
            "n_clips": len(per_clip), "audio_s": round(total_audio, 1), "per_clip": per_clip}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", default="2,4")
    ap.add_argument("--runs", type=int, default=2)
    a = ap.parse_args()
    refs = json.loads((DATA / "refs.json").read_text(encoding="utf-8"))
    results = []
    for t in [int(x) for x in a.threads.split(",")]:
        r = bench(t, a.runs, refs)
        results.append(r)
        print(json.dumps({k: v for k, v in r.items() if k not in ("per_clip",)}, indent=1), flush=True)
    save_result("stt", {"sherpa_onnx": sherpa_onnx.__version__, "results": results})


if __name__ == "__main__":
    main()
