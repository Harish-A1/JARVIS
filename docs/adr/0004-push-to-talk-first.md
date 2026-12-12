# ADR-0004: Push-to-talk first; wake word and barge-in later

* Status: Accepted
* Date: 2026-12-12

## Context
Hands-free voice needs always-on VAD, a wake-word model, endpointing, acoustic echo handling (so
the assistant does not hear itself) and barge-in. Each adds CPU, RAM and failure modes. There is
currently no working microphone at all, and a Bluetooth headset mic (HFP) is narrowband.

## Decision
Phase 0–2 use **push-to-talk**: `ptt.start` / `ptt.stop` messages from the UI delimit the utterance.
Pressing PTT (or sending text) while the assistant is thinking/speaking **pre-empts** the current
turn — a button-driven barge-in with no VAD. Until a microphone exists, the voice path is exercised
with mock audio and WAV files (`--audio-in wav:<file>`). Wake word, VAD endpointing and true
barge-in are Phase 3.

## Consequences
* + No always-on audio processing: ~0 % CPU when idle (measured).
* + No echo-cancellation problem: capture only happens while the user holds the key.
* + Development and tests do not need a microphone.
* − Less magical UX until Phase 3.
* The state machine already has the states Phase 3 needs (`listening` can later be entered by VAD
  or wake word instead of a key), and the protocol's `capabilities` lets the UI discover it.

## Alternatives considered
* **Always-on VAD from day one** — more CPU and complexity before the basics work, and untestable
  without a microphone.
* **Wake word first** — same, plus false-trigger tuning.
