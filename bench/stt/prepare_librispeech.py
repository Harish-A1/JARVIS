"""Fetch a small LibriSpeech test-clean subset (CC BY 4.0) without downloading all 346 MB.

Streams https://www.openslr.org/resources/12/test-clean.tar.gz and stops once N
utterances (spread over several chapters) with transcripts have been collected.
Output: <data dir>/datasets/librispeech-test-clean-subset/{*.wav, refs.json}

    python -I bench/stt/prepare_librispeech.py --n 20
"""
from __future__ import annotations

import argparse
import io
import json
import os
import tarfile
from pathlib import Path

import requests
import soundfile as sf

URL = "https://www.openslr.org/resources/12/test-clean.tar.gz"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--per-chapter", type=int, default=4)
    ap.add_argument("--out", default=os.path.join(os.environ.get("JARVIS_DATA_DIR") or os.path.join(os.path.dirname(__file__), "..", "..", "data"),
                                                  "datasets", "librispeech-test-clean-subset"))
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    audio: dict[str, bytes] = {}
    trans: dict[str, str] = {}
    per_chapter: dict[str, int] = {}
    with requests.get(URL, stream=True, timeout=60) as r:
        r.raise_for_status()
        r.raw.decode_content = True
        with tarfile.open(fileobj=r.raw, mode="r|gz") as tf:
            for m in tf:
                if not m.isfile():
                    continue
                name = m.name.rsplit("/", 1)[-1]
                if name.endswith(".trans.txt"):
                    for line in tf.extractfile(m).read().decode().splitlines():
                        uid, text = line.split(" ", 1)
                        trans[uid] = text
                elif name.endswith(".flac"):
                    uid = name[:-5]
                    chap = uid.rsplit("-", 1)[0]
                    if per_chapter.get(chap, 0) < a.per_chapter:
                        audio[uid] = tf.extractfile(m).read()
                        per_chapter[chap] = per_chapter.get(chap, 0) + 1
                done = [u for u in audio if u in trans]
                if len(done) >= a.n:
                    break
    refs = {}
    for uid in sorted(u for u in audio if u in trans)[: a.n]:
        data, sr = sf.read(io.BytesIO(audio[uid]), dtype="float32")
        sf.write(out / f"{uid}.wav", data, sr, subtype="PCM_16")
        refs[uid] = {"text": trans[uid], "duration_s": round(len(data) / sr, 2)}
    (out / "refs.json").write_text(json.dumps(refs, indent=1), encoding="utf-8")
    tot = sum(v["duration_s"] for v in refs.values())
    print(f"{len(refs)} clips, {tot:.1f} s total -> {out}")


if __name__ == "__main__":
    main()
