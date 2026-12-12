import json

import httpx
import pytest

from jarvis_core.backends.openai_compat import OpenAICompatLLM
from jarvis_core.interfaces import LLMError, LLMUnavailableError

MSGS = [{"role": "user", "content": "hi"}]


def sse(*objs, done=True):
    lines = [f"data: {json.dumps(o)}\n\n" for o in objs]
    if done:
        lines.append("data: [DONE]\n\n")
    return "".join(lines)


def chunk(content=None, finish=None):
    delta = {} if content is None else {"content": content}
    return {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def backend(handler):
    return OpenAICompatLLM(base_url="http://llm.test/v1", transport=httpx.MockTransport(handler))


async def collect(llm):
    return [c async for c in llm.stream_chat(MSGS)]


async def test_streams_deltas_and_sends_request():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        body = sse({"choices": [{"delta": {"role": "assistant"}}]}, chunk("Hel"), chunk("lo."), chunk(finish="stop"))
        return httpx.Response(200, text=": keep-alive\n\n" + body, headers={"content-type": "text/event-stream"})

    llm = backend(handler)
    out = await collect(llm)
    assert "".join(c.text for c in out) == "Hello."
    assert out[-1].finish_reason == "stop"
    assert seen["url"] == "http://llm.test/v1/chat/completions"
    assert seen["body"]["stream"] is True and seen["body"]["messages"] == MSGS
    await llm.aclose()


async def test_length_finish_reason_passes_through():
    llm = backend(lambda r: httpx.Response(200, text=sse(chunk("a"), chunk(finish="length"))))
    out = await collect(llm)
    assert out[-1].finish_reason == "length"


async def test_stream_without_finish_reason_still_finishes():
    llm = backend(lambda r: httpx.Response(200, text=sse(chunk("a"), done=False)))
    out = await collect(llm)
    assert out[-1].finish_reason == "stop"


async def test_http_error_status():
    llm = backend(lambda r: httpx.Response(503, text="Loading model"))
    with pytest.raises(LLMError, match="503"):
        await collect(llm)


async def test_error_object_in_stream():
    llm = backend(lambda r: httpx.Response(200, text=sse({"error": {"message": "context too long"}})))
    with pytest.raises(LLMError, match="context too long"):
        await collect(llm)


async def test_malformed_sse():
    llm = backend(lambda r: httpx.Response(200, text="data: {nope\n\n"))
    with pytest.raises(LLMError, match="malformed"):
        await collect(llm)


async def test_connect_error_is_unavailable():
    def handler(req):
        raise httpx.ConnectError("refused", request=req)

    llm = backend(handler)
    with pytest.raises(LLMUnavailableError):
        await collect(llm)
    assert await llm.health() is False


async def test_real_closed_port_is_unavailable():
    llm = OpenAICompatLLM(base_url="http://127.0.0.1:9/v1", connect_timeout=1.0)
    with pytest.raises(LLMUnavailableError):
        await collect(llm)
    await llm.aclose()


async def test_health_ok():
    llm = backend(lambda r: httpx.Response(200, json={"data": []}))
    assert await llm.health() is True


@pytest.mark.parametrize("mode,expected", [("off", {"enable_thinking": False}), ("auto", None)])
def test_reasoning_config_controls_extra_body(mode, expected):
    from jarvis_core.backends import build_engines

    from .conftest import fast_config

    llm = build_engines(fast_config(llm="openai", llm_reasoning=mode)).llm
    assert llm.extra_body.get("chat_template_kwargs") == expected


async def test_extra_body_is_sent():
    seen = {}

    def handler(req):
        seen.update(json.loads(req.content))
        return httpx.Response(200, text=sse(chunk("ok", finish="stop")))

    llm = OpenAICompatLLM(
        base_url="http://llm.test/v1",
        transport=httpx.MockTransport(handler),
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    await collect(llm)
    assert seen["chat_template_kwargs"] == {"enable_thinking": False}
