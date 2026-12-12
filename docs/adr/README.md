# Architecture Decision Records

Short records of decisions that shape JARVIS. Format: context → decision → consequences →
alternatives. To change a decision, add a new ADR that supersedes the old one (and mark the old one
`Superseded by ADR-NNNN`); don't rewrite history.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-python-core-tauri-ui.md) | Python core process + Tauri 2 thin UI over a local WebSocket | Accepted |
| [0002](0002-llama-server-openai-api.md) | LLM runs in llama-server, accessed via the OpenAI-compatible API | Accepted |
| [0003](0003-onnx-first-no-torch.md) | ONNX Runtime / llama.cpp / sherpa-onnx at runtime; no PyTorch | Accepted |
| [0004](0004-push-to-talk-first.md) | Push-to-talk first; wake word and barge-in later | Accepted |
| [0005](0005-existing-hardware-only.md) | Existing hardware only | Accepted |
| [0006](0006-websocket-json-protocol.md) | Versioned JSON event protocol with Origin allow-list | Accepted |

Template: copy [`template.md`](template.md).
