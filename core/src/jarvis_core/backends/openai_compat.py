"""LLM backend for any OpenAI-compatible ``/v1/chat/completions`` server.

Primary target: llama.cpp ``llama-server`` (default ``http://127.0.0.1:8080/v1``), but anything
speaking the same API works (LM Studio, Ollama's /v1, vLLM, a cloud endpoint...). See
docs/adr/0002-llama-server-openai-api.md.

Degrades gracefully: if the server is down, ``stream_chat`` raises :class:`LLMUnavailableError`
(-> protocol ``error {code: llm_unavailable}``, state ``error`` -> ``idle``) and the core keeps
running; the next turn simply tries again.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from ..interfaces import ChatMessage, LLMBackend, LLMChunk, LLMError, LLMUnavailableError

log = logging.getLogger(__name__)


class OpenAICompatLLM(LLMBackend):
    name = "openai-compat"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080/v1",
        model: str = "local",
        api_key: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 512,
        connect_timeout: float = 3.0,
        read_timeout: float = 120.0,
        extra_body: dict[str, Any] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,  # for tests
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.extra_body = extra_body or {}
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            transport=transport,
            trust_env=False,  # never route localhost traffic through a system proxy
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def health(self) -> bool:
        try:
            r = await self._client.get(f"{self.base_url}/models", timeout=2.0)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def warmup(self, messages: Sequence[ChatMessage]) -> None:
        """Evaluate ``messages`` once (1 output token) so llama-server caches the prompt prefix;
        the first real turn then only processes the new tokens."""
        body = {"model": self.model, "messages": list(messages), "max_tokens": 1, "stream": False,
                "temperature": 0, **self.extra_body}
        r = await self._client.post(f"{self.base_url}/chat/completions", json=body)
        r.raise_for_status()

    async def stream_chat(self, messages: Sequence[ChatMessage]) -> AsyncIterator[LLMChunk]:
        body = {
            "model": self.model,
            "messages": list(messages),
            "stream": True,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            **self.extra_body,
        }
        url = f"{self.base_url}/chat/completions"
        try:
            async with self._client.stream("POST", url, json=body) as resp:
                if resp.status_code != 200:
                    detail = (await resp.aread()).decode("utf-8", "replace")[:300]
                    raise LLMError(f"LLM server returned HTTP {resp.status_code}: {detail}")
                async for chunk in _parse_sse(resp.aiter_lines()):
                    yield chunk
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise LLMUnavailableError(
                f"Cannot reach LLM server at {self.base_url} (is llama-server running?): {e}"
            ) from e
        except httpx.TimeoutException as e:
            raise LLMError(f"LLM server timed out: {e!r}") from e
        except httpx.HTTPError as e:
            raise LLMError(f"LLM request failed: {e!r}") from e


async def _parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[LLMChunk]:
    """Parse an OpenAI-style SSE stream of ``chat.completion.chunk`` objects."""
    finished = False
    async for line in lines:
        if not line or line.startswith(":") or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            obj = json.loads(data)
        except ValueError as e:
            raise LLMError(f"malformed SSE data from LLM server: {data[:200]!r}") from e
        if "error" in obj:
            err = obj["error"]
            raise LLMError(f"LLM server error: {err.get('message', err) if isinstance(err, dict) else err}")
        for choice in obj.get("choices") or []:
            delta = choice.get("delta") or {}
            text = delta.get("content") or ""
            reason = choice.get("finish_reason")
            if text or reason:
                finished = finished or bool(reason)
                yield LLMChunk(text, reason)
    if not finished:
        yield LLMChunk(finish_reason="stop")
