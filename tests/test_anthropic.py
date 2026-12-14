import json
from pathlib import Path

import httpx
import pytest

from gatey.errors import ProviderError, ProviderUnavailable
from gatey.providers.anthropic import AnthropicProvider
from gatey.types import ChatRequest, Message

pytestmark = pytest.mark.anyio
FIX = Path(__file__).parent / "fixtures" / "anthropic"


def provider(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.anthropic.com")
    return AnthropicProvider(api_key="sk-test", client=client)


def chat_req(**kw):
    return ChatRequest(
        model="gatey-claude",
        messages=[Message(role="system", content="Be brief."), Message(role="user", content="Hello")],
        **kw,
    )


async def test_anthropic_request_translation():
    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = json.loads(request.content)
        seen["headers"] = request.headers
        seen["path"] = request.url.path
        return httpx.Response(200, json=json.loads((FIX / "message.json").read_text()))

    await provider(handler).complete(chat_req(temperature=0.2), "claude-opus-5-5")
    body = seen["body"]
    assert seen["path"] == "/v1/messages"
    assert body["system"] == "Be brief."
    assert body["messages"] == [{"role": "user", "content": "Hello"}]
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 16000
    assert "temperature" not in body
    assert seen["headers"]["anthropic-version"] == "2023-06-01"
    assert seen["headers"]["x-api-key"] == "sk-test"


async def test_anthropic_response_translation():
    p = provider(lambda r: httpx.Response(200, json=json.loads((FIX / "message.json").read_text())))
    resp = await p.complete(chat_req(), "claude-opus-5-5")
    assert resp.content == "Hi! My name is Claude."
    assert resp.finish_reason == "stop"
    assert resp.usage.prompt_tokens == 2095
    assert resp.usage.completion_tokens == 503


async def test_anthropic_stream_translation():
    text = (FIX / "stream.txt").read_text()
    p = provider(lambda r: httpx.Response(200, text=text, headers={"content-type": "text/event-stream"}))
    chunks = [c async for c in p.stream(chat_req(), "claude-opus-5-5")]
    assert "".join(c.delta for c in chunks) == "Hello!"
    assert chunks[-1].finish_reason == "stop"
    assert chunks[-1].usage.prompt_tokens == 25
    assert chunks[-1].usage.completion_tokens == 15


async def test_anthropic_stream_error_event_raises():
    text = 'event: error\ndata: {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}\n\n'
    p = provider(lambda r: httpx.Response(200, text=text))
    with pytest.raises(ProviderError) as e:
        [c async for c in p.stream(chat_req(), "claude-opus-5-5")]
    assert e.value.status == 529
    assert "Overloaded" in e.value.message


async def test_anthropic_529_retryable_with_retry_after():
    body = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    p = provider(lambda r: httpx.Response(529, json=body, headers={"retry-after": "3"}))
    with pytest.raises(ProviderError) as e:
        await p.complete(chat_req(), "claude-opus-5-5")
    assert e.value.status == 529
    assert e.value.retryable is True
    assert e.value.retry_after == 3.0


async def test_anthropic_400_not_retryable_message_passed_through():
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": "messages: field required"}}
    p = provider(lambda r: httpx.Response(400, json=body))
    with pytest.raises(ProviderError) as e:
        await p.complete(chat_req(), "claude-opus-5-5")
    assert e.value.retryable is False
    assert "messages: field required" in e.value.message


async def test_anthropic_unreachable_is_503():
    def handler(r):
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderUnavailable) as e:
        await provider(handler).complete(chat_req(), "claude-opus-5-5")
    assert "api.anthropic.com" in e.value.message
