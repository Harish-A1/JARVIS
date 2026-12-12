# Phase 0 benchmarks: what this machine can actually do

Fast-track run, 12 Dec 2026. The goal was **one usable default per component**
(LLM, STT, TTS) for the first JARVIS prototype, not an exhaustive survey. All numbers
were measured on the target machine. Raw results are in [`results/`](results/) and the
scripts in [`/bench`](../../bench/) re-run everything.

## TL;DR: chosen defaults

| Component | Default | Fallback | Key numbers (this machine) |
|---|---|---|---|
| LLM | **Qwen3.5-2B Q4_K_M** on **llama.cpp Vulkan** (iGPU), reasoning off | Qwen3.5-0.8B Q4_K_M (chat only) | ~10 tok/s generation; TTFT **1.8 s** once the system prompt is cached (6.4 s cold); schema-constrained tool calls 10/10; ~2.2 GB RAM |
| STT | **Parakeet TDT 0.6B v2 int8** (sherpa-onnx) + Silero VAD, 4 threads | same model at 2 threads (RTF 0.115), or Moonshine base (not measured) | WER **2.6 %** (20 LibriSpeech clips), RTF **0.08**, **0.29 s** to decode a 3–5 s utterance, ~1.0 GB RAM |
| TTS | **Kokoro-82M v1.0 fp32** (sherpa-onnx), 4 threads, voice af_heart (or bm_george) | Kokoro fp32 at 2 threads (RTF 0.6) when the CPU is busy; Piper if RAM is critical (not measured) | time-to-first-audio **0.93 s** for a 4.4 s sentence, RTF **0.45**, ~0.8 GB RAM. int8 is 3.5× *slower* here |

Estimated voice turn (end of speech → first audio): **≈ 2.6–4.6 s**, computed from the measured parts (no end-to-end pipeline
run here; jarvis-core measures that):

| Step | Time |
|---|---|
| VAD end-of-speech hang-over (`min_silence_duration`) | 0.4 s (configurable) |
| Parakeet decode of a ~4 s utterance | 0.3 s |
| LLM TTFT, system prompt cached | 0.9 s (jarvis-core median) to 1.8 s (this bench, ~100 new tokens) |
| LLM until the first full sentence (~10 tok/s) | +0.6 to +1.2 s (a short first clause is faster than a full sentence) |
| Kokoro synthesis of the first chunk | ~0.4 s (short clause, extrapolated from RTF 0.45) to 0.9 s (measured, full sentence) |
| **Total, end of speech → first audio** | **≈ 2.6 s (best case) to ≈ 4.6 s** |

**Measured end to end through jarvis-core** with these defaults, a WAV input, a short
first TTS chunk and synthesis overlapped with playback: transcript 0.17–0.22 s after end of
speech, first LLM token 0.70–0.84 s, **speech starts 3.0–3.8 s after end of speech**.
Private RAM: llama-server 2.2–2.4 GB, core with Kokoro fp32 + Parakeet 1.75 GB.

After that, speech keeps flowing: generation (~10 tok/s ≈ 7 words/s) and TTS (RTF 0.45)
both run faster than real-time speech (~2.5 words/s).

## Hardware and conditions

| | |
|---|---|
| CPU | AMD Ryzen 5 5600GT (Zen 3, 6C/12T, AVX2, no AVX-512) |
| GPU | Radeon Vega 7 iGPU, Vulkan 1.3 (AMD driver 31.0.21925.1001), UMA, fp16 yes, int-dot no, no matrix cores; llama.cpp sees 8 GB shared |
| RAM | 16 GB DDR4-2667 **single channel** (~21 GB/s theoretical): token generation is memory-bandwidth bound |
| OS | Windows 11 Pro 10.0.26300 |
| Typical state | browsers open, builds running: **2.2–5 GB Available RAM**, 10–50 % background CPU, page file nearly fully committed |

"Available RAM" is Windows' *Available* counter (free + standby), i.e. what a new
process can get without paging.

## Method

* **One measurement at a time.** Before every measured run, `bench/common/hw.py`
  samples Available RAM and background CPU% for 3 s. If Available < 3.5 GB or
  CPU > 25 %, it waits and retries (bounded, `BENCH_MAX_WAIT_S`). Runs that still
  start under those conditions are flagged `noisy` in the raw results. All runs
  reported in the tables below are **not noisy** unless marked `*`.
* **Repeats:** 2 runs per measurement (llama-bench `-r 2`, after a warmup), median
  reported. This was a fast-track decision; numbers are good to roughly ±10 %.
* **Memory:** peak working set of the measured process tree (polled every 50 ms),
  plus the largest drop in system Available RAM during the run, which captures the
  iGPU/UMA buffers that do not appear in a process's RSS.
* **Noise matters:** the first Qwen3.5-0.8B pass ran with 26–48 % background CPU and
  came out 20–25 % slower on CPU (tg 16.6 vs 21.9 tok/s), with Vulkan+12 threads
  collapsing to 9.8 tok/s. The clean re-run is what is reported.

Software: llama.cpp **b13171** (official `win-cpu-x64` and `win-vulkan-x64` builds,
11 Dec 2026), sherpa-onnx **2.0.4** (bundled ONNX Runtime, no torch), Python 3.12.10.

## A. LLM (llama.cpp)

Models: the current official small Qwen line, Qwen3.5 0.8B / 2B / 4B, GGUF Q4_K_M
from `unsloth/Qwen3.5-*-GGUF` (Apache-2.0). Qwen3.8 and Qwen4 (both released after
Qwen3.5) have no official small dense models yet, only third-party distills.

### Throughput (llama-bench, pp512 / tg128)

| Model | Config | pp512 tok/s | tg128 tok/s | Peak RSS MB | Avail RAM before (GB) | BG CPU % |
|---|---|---|---|---|---|---|
| Qwen3.5-0.8B-Q4_K_M | cpu-t6 | 258.961 | 21.911 | 829.0 | 3.84 | 19.9 |
| Qwen3.5-0.8B-Q4_K_M | cpu-t12 | 270.97 | 18.514 | 832.2 | 3.91 | 9.0 |
| Qwen3.5-0.8B-Q4_K_M | vulkan-t6 | 400.093 | 20.803 | 1347.8 | 3.91 | 23.5 |
| Qwen3.5-0.8B-Q4_K_M | vulkan-t12 | 393.803 | 20.491 | 1347.9 | 3.92 | 15.1 |
| Qwen3.5-2B-Q4_K_M | cpu-t6 | 117.543 | 9.855 | 1890.4 | 3.59 | 11.5 |
| Qwen3.5-2B-Q4_K_M | cpu-t12 | 145.897 | 8.479 | 1893.6 | 4.24 | 21.8 |
| Qwen3.5-2B-Q4_K_M | vulkan-t6 | 182.549 | 9.307 | 2299.6 | 4.01 | 18.5 |
| Qwen3.5-2B-Q4_K_M | vulkan-t12 | 168.678 | 9.946 | 2299.8 | 4.17 | 18.7 |
| Qwen3.5-4B-Q4_K_M | cpu-t6 | 48.405 | 4.43 | 4153.2 | 3.74 | 17.7 |
| Qwen3.5-4B-Q4_K_M | cpu-t12 | 64.572 | 4.497 | 4156.9 | 3.66 | 15.8 |
| Qwen3.5-4B-Q4_K_M | vulkan-t6 | 73.762 | 4.629 | 3857.9 | 4.95 | 18.2 |
| Qwen3.5-4B-Q4_K_M | vulkan-t12 | 70.156 | 4.329 | 3841.9 | 4.96 | 13.8 |

All rows above are clean (not noisy). Peak RSS includes the memory-mapped weights. On Vulkan the iGPU buffers live in shared system RAM, so RAM use is similar on both backends (+0.4–0.5 GB on Vulkan for 0.8B/2B, −0.3 GB for 4B).

Findings:
* **Generation (tg) is the same on CPU and iGPU** for every size (0.8B ≈ 21, 2B ≈ 9.5–10,
  4B ≈ 4.5 tok/s). Both share the same single-channel DDR4, and generation is
  bandwidth-bound (2B: 1.28 GB × ~10 tok/s ≈ 13 GB/s, ~60 % of theoretical).
* **Prompt processing is 1.15–1.55× faster on Vulkan.** That is what drives
  time-to-first-token, so Vulkan wins. It also leaves the CPU cores free for STT/TTS.
* **12 threads do not help generation**: CPU tg drops ~15 % for 0.8B/2B and is flat for 4B (SMT threads only help CPU prompt processing, +5–33 %). Use `-t 6`.
* **4B is too heavy for this machine as used day-to-day:** 4.5 tok/s (only a
  small margin over speaking pace, ~3.3 tok/s, and ~4–5 s to a first sentence) and ~4 GB resident, more than the
  ~3 GB usually free. It would page with browsers open.

### Voice turn (llama-server, streaming)

Setup: `llama-server -c 4096 -np 1 --jinja --reasoning off`, plus
`chat_template_kwargs: {"enable_thinking": false}` per request. Qwen3.5 thinks by
default; every stream was checked to contain 0 reasoning characters. The system
prompt ([`bench/llm/system_prompt.txt`](../../bench/llm/system_prompt.txt)) is a
realistic JARVIS persona with rules and tool descriptions: **784 tokens** (aimed at
~600, came out longer). The user question is a short spoken sentence.

* *Cold*: `cache_prompt=false`, so the full 818-token prompt is processed.
* *Turn 2*: system + Q1 + A1 + Q2 with `cache_prompt=true`. The server's `cache_n`
  confirms 814 tokens reused, so only the new ~100 tokens are processed. This also
  works on Qwen3.5's hybrid (DeltaNet + attention) architecture.
* *Short prompt*: the user question only, no system prompt. A sanity check, matching
  the 0.13–0.40 s seen through the core.
* *Tool calls*: 10 prompts (open app ×3, set volume ×3, search files ×2, answer-only ×2),
  temperature 0, with `response_format: json_schema` (llama-server compiles it to a
  grammar) and without.

| Model | Backend | Sys prompt tok | Cold TTFT s | Cold 1st sentence s | Turn-2 TTFT s (cached tok) | Turn-2 1st sentence s | Short-prompt TTFT s | Gen tok/s | Tool calls valid/correct % (schema) | Unconstrained valid % | Peak RSS MB |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen3.5-2B-Q4_K_M | vulkan t6 | 784 | 6.377 | 8.867 | 1.785 (814) | 2.966 | 0.366 | 10.6 | 100/100 | 0 | 2237.9 |
| Qwen3.5-0.8B-Q4_K_M (a) | vulkan t6 | 784 | 4.454 | 4.909 | 1.269 (814) | 2.341 | None | 19.6 | 100/30 | 0 | 1238.2 |

(a) = the 0.8B run predates the explicit `--reasoning off` flag; thinking was disabled via
`enable_thinking: false` only. The 2B run shows that is equivalent (0 reasoning characters either way).
The short-prompt TTFT was added after that run.

Cross-check through the application, same 2B Vulkan setup with a startup warm-up
request, measured end-to-end through jarvis-core: **median TTFT 0.86 s (0.69–1.19 s) over 5 turns,
turn 1 0.75 s**, 9–11 tok/s, 47–125 tokens re-evaluated per turn.

Findings:
* **Cache the system prompt.** Cold TTFT is dominated by prompt processing (784 tokens
  at ~130 tok/s in-server = ~6 s). With prefix caching it falls to 1.3–1.8 s. jarvis-core
  should send one warm-up request with the system prompt at startup, keep
  `-np 1` and `cache_prompt: true`, and never change the system prompt between turns
  (put dynamic data such as time or tool results *after* it).
* **Always use schema-constrained output for tool calls.** With the schema, 2B was
  10/10 valid and correct. Without it, the intent was right 10/10 but every reply
  invented its own JSON shape (`{"action": ...}`, `{"app": ...}`), so 0/10 matched. (The
  unconstrained prompt only said "reply with JSON". A worked example would help, but the
  grammar makes it unnecessary.)
* **0.8B is fast but not a reliable router:** JSON 10/10 valid, but only 3/10 correct
  tool + arguments. Use it as a chat-only fallback.

**LLM pick:** Qwen3.5-2B Q4_K_M on Vulkan.

```
data\bin\llama-b13171-vulkan\llama-server.exe ^
  -m data\models\llm\Qwen3.5-2B-Q4_K_M.gguf ^
  --port 8080 -c 4096 -t 6 -ngl 99 -np 1 --jinja --reasoning off --no-webui
```
CPU-only alternative (same generation speed, ~35 % slower prompt processing, ~400 MB
less RAM): `llama-b13171-cpu\llama-server.exe` with `-ngl 0`.
Client reference: [`bench/reference/llm_client.py`](../../bench/reference/llm_client.py)
(sentence streaming + grammar-constrained routing).

## B. STT (sherpa-onnx)

Setup: `sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8` (NVIDIA Parakeet TDT 0.6B v2, CC-BY-4.0,
English, int8 ONNX, 460 MB download), Silero VAD (`silero_vad.onnx`, MIT; threshold 0.5,
min silence 0.4 s). Test set: 20 utterances from LibriSpeech **test-clean** (CC BY 4.0;
2 speakers, 6 chapters, 122.7 s, 1.8–17.5 s each), streamed out of the OpenSLR archive by
[`bench/stt/prepare_librispeech.py`](../../bench/stt/prepare_librispeech.py). Every clip
goes through VAD and then offline decoding of each speech segment, the same path as the
live pipeline. WER uses jiwer after upper-casing and stripping punctuation.

| model | threads | wer_pct | rtf_overall | vad_rtf | latency_3to5s_median_s | load_s | peak_rss_mb | noisy |
|---|---|---|---|---|---|---|---|---|
| sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8 | 2 | 2.62 | 0.115 | 0.0095 | 0.418 | 8.8 | 1011.0 | True |
| sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8 | 4 | 2.62 | 0.0817 | 0.0107 | 0.286 | 5.76 | 1011.0 | True |

* Both runs were flagged noisy only because Available RAM was 3.1 GB (CPU 10–17 %);
  the application independently measured RTF 0.105 with an exact transcript.
* Remaining "errors" are mostly normalisation ("dustpan" vs "dust pan", the proper noun
  "Chingachgook", "is"/"was") rather than misrecognitions.
* 4 threads gives ~30 % lower latency than 2. Silero VAD costs ~1 % of real time.
* Peak RSS is for the whole Python process (Python + numpy + model): ~1.0 GB.

Reference implementation: [`bench/reference/stt_parakeet_vad.py`](../../bench/reference/stt_parakeet_vad.py).

## C. TTS (sherpa-onnx)

Setup: Kokoro-82M **v1.0** (Apache-2.0) as packaged by sherpa-onnx
(`kokoro-multi-lang-v1_0`, fp32, 310 MB, and `kokoro-int8-multi-lang-v1_0`, 109 MB),
`max_num_sentences=1`, 24 kHz output. Time-to-first-audio = time until the generation
callback delivers the first samples for one sentence. Kokoro is not streaming within a
sentence, so this is the full synthesis time of that sentence. RTF is measured on a
3-sentence reply. 3 runs, median; each variant in its own process.

| engine | threads | ttfa_s | sentence_rtf | reply_rtf | load_s | peak_rss_mb | model_mb | noisy |
|---|---|---|---|---|---|---|---|---|
| kokoro-82M-v1.0-fp32 | 4 | 0.931 | 0.472 | 0.442 | 2.73 | 798.8 | 310.5 | False |
| kokoro-82M-v1.0-int8 | 4 | 3.491 | 1.726 | 1.599 | 3.18 | 622.6 | 108.9 | False |

fp32 at 2 threads (same run, clean): TTFA 1.23 s, sentence RTF 0.67, reply RTF 0.61, load 3.1 s. (This row is
missing from `results/tts.jsonl` because of a script bug, since fixed; the values are from the run log.)

* **fp32 beats int8 by 3.5× on this CPU.** Likely cause: the int8 export uses dynamically
  quantised ops, and Zen 3 has no VNNI instructions to speed them up (not verified further). The application measured the same (int8 RTF ~1.5,
  fp32 0.50–0.66).
* **Word dropping (important).** With sherpa-onnx 2.0.4, Kokoro multi-lang needs a lexicon
  (with none it outputs nothing), and **words missing from the lexicon are silently skipped**
  (`OOV word skipped` on stderr; there is no espeak fallback). `lexicon-us-en.txt` even lacks
  "minutes". Passing `lexicon-us-en.txt,lexicon-gb-en.txt,lexicon-zh.txt` fixes common words,
  but names and jargon (e.g. uncommon personal names, "Kubernetes") are still dropped. jarvis-core needs a
  custom-lexicon step (e.g. espeak-ng phonemes for unknown words) before this is production-quality.
* Piper was not needed: Kokoro fp32 is fast enough for sentence-by-sentence streaming.

Reference implementation: [`bench/reference/tts_kokoro.py`](../../bench/reference/tts_kokoro.py).

## Honest limitations

* **RAM is the real constraint, not speed.** LLM (2.2 GB) + STT (~1.0 GB) + TTS (~0.8 GB)
  is about **4 GB resident**, more than the ~3 GB usually free with browsers open
  (the page file was ~93 % committed during testing). Expect some paging or memory
  compression until something gives: running STT and TTS in one process (shared runtime,
  saves a few hundred MB), unloading STT while speaking, or the 0.8B LLM (−1 GB) when the
  machine is busy.
* **Cold start is slow:** first-ever TTFT with a 784-token system prompt is 6.4 s. Warm the
  cache at startup. A prompt-cache save/restore to disk (`--slot-save-path`) is not tested yet.
* **Small samples.** 2 runs per point (fast track); STT WER is from 20 clips of 2 native
  speakers. It says nothing about accented speech, far-field microphones
  or noise. No live microphone was available.
* **Contention was not measured.** STT/TTS on the CPU while the LLM generates on the iGPU
  share the same memory bus. Expect some slowdown when they overlap.
* **Noise:** builds were running in parallel. Gated runs reduce but cannot remove
  this; the first 0.8B pass was 20–25 % slow and was redone. Rows flagged noisy in
  `results/` are kept for transparency.
* **Tool-calling check is a smoke test** (10 single-turn prompts, 3 tools + answer).
* Kokoro drops out-of-lexicon words (see C).

## Worth exploring later

* **Speculative decoding (Qwen3.5-0.8B drafting for 2B, `-md`)**: generation is bandwidth-bound, so a cheap draft could raise 2B tok/s noticeably.
* **Qwen3.5-9B (UD-IQ3_XXS, 4.0 GB)**: documents the quality ceiling; needs >4.5 GB free and would likely run at ~2 tok/s.
* **MoE: LFM2.5-8B-A1B (5.2 GB Q4_K_M, ~1B active)**: could give near-4B quality at near-1B speed, if paging of inactive experts is tolerable.
* **Gemma 4 E2B / E4B (Apache-2.0)**: alternative small models whose per-layer embeddings can stay memory-mapped; may beat Qwen3.5 on tool calls.
* **Full thread sweep (4/8 threads) and partial Vulkan offload**: 4 LLM threads might free cores for STT/TTS at little cost.
* **CPU-vs-iGPU contention test**: quantifies how much Vulkan frees the CPU for TTS while the LLM is generating.
* **Moonshine v2 tiny/base (28/106 MB)**: much lighter STT if Parakeet's ~1 GB is too much; **Nemotron-3.5 0.6B streaming** for live partial transcripts.
* **Whisper baseline**: only for comparison; Parakeet v2 already gives 2.6 % WER at RTF 0.08.
* **Kitten TTS v0.8 (25–60 MB), Pocket TTS (voice cloning), Supertonic-3**: smaller/faster voices; Kitten may avoid Kokoro's lexicon problem.
* **Tool calling at scale**: more tools, multi-turn, and the native OpenAI `tools` API through `--jinja` instead of a hand-written schema.
* **Parakeet TDT 0.6B v3 (multilingual)**: for the pluggable-language goal.
* **Prompt-cache persistence** (`--slot-save-path`) to skip the 6 s cold start after a restart.

## Re-running

```bash
bash bench/fetch_models.sh                                   # ~6.5 GB into the data dir
py -3.12 -m venv data\venv-bench
data\venv-bench\Scripts\python.exe -m pip install -r bench\requirements.txt
set PY=data\venv-bench\Scripts\python.exe
%PY% bench\llm\run_llama_bench.py Qwen3.5-0.8B-Q4_K_M.gguf Qwen3.5-2B-Q4_K_M.gguf Qwen3.5-4B-Q4_K_M.gguf
%PY% bench\llm\server_turn.py Qwen3.5-2B-Q4_K_M.gguf --backend vulkan --threads 6
%PY% -I bench\stt\prepare_librispeech.py --n 20
%PY% bench\stt\run_stt.py --threads 2,4
%PY% bench\tts\run_tts.py --variants fp32 --threads 2,4 --wav-dir <dir>
%PY% bench\tts\run_tts.py --variants int8 --threads 4 --wav-dir <dir>  & rem separate process = clean peak RAM
%PY% bench\summarize.py                                      # markdown tables from results/
```
Set `BENCH_MAX_WAIT_S` (default 900) to bound how long a run waits for quiet conditions.
