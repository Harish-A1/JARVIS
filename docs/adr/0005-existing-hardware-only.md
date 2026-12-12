# ADR-0005: Existing hardware only

* Status: Accepted (project constraint)
* Date: 2026-12-12

## Context
The target machine is a Ryzen 5 5600GT (Zen 3, 6C/12T, AVX2), Radeon Vega 7 iGPU (Vulkan 1.3; no
ROCm, no NPU), 16 GB DDR4-2667 in **single channel** (~21 GB/s theoretical), Windows 11. The user
keeps browsers open, so typically only ~3 GB RAM is free. There is no working microphone right now.

## Decision
Design for this machine as it is. Do **not** recommend buying or upgrading hardware (RAM, GPU,
dual-channel kit, microphone, NPU). Never close or kill the user's processes to free memory.
When something is too heavy, try a smaller or more efficient alternative (smaller model, int8/Q4
quantisation, fewer threads, lazy loading) and document the measured limitation honestly instead
of declaring the hardware insufficient. Slower responses are acceptable.

## Consequences
* Memory budget ≤ ~2.5 GB for the whole assistant; 0.8–2 B parameter Q4 LLMs are the realistic
  range (bandwidth-bound generation ≈ 13–30 tok/s by arithmetic; measured 20–23 tok/s for 0.8B).
* Streaming and early speech are mandatory to make latency feel acceptable.
* Every component must report measured RAM/CPU (see `docs/architecture.md` §9 and `docs/benchmarks/`).
* Vulkan offload is evaluated by measurement only; it shares system RAM and bandwidth.

## Alternatives considered
* Hardware upgrades and paid cloud APIs — excluded by the user. (A cloud LLM endpoint remains
  *technically* pluggable via ADR-0002 but is never required.)
