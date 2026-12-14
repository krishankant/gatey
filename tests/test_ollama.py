import json
from pathlib import Path

import httpx
import pytest

from gatey.errors import ProviderError, ProviderTimeout, ProviderUnavailable
from gatey.providers.ollama import OllamaProvider
from tests.helpers import req

pytestmark = pytest.mark.anyio
FIX = Path(__file__).parent / "fixtures" / "ollama"
URL = "http://localhost:11434"


def provider(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=URL)
    return OllamaProvider(base_url=URL, client=client)


async def test_ollama_request_uses_native_api():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=json.loads((FIX / "chat.json").read_text()))

    await provider(handler).complete(req("hi", temperature=0.0, max_tokens=50), "llama3.2:3b")
    assert seen["path"] == "/api/chat"
    assert seen["body"]["model"] == "llama3.2:3b"
    assert seen["body"]["stream"] is False
    assert seen["body"]["messages"] == [{"role": "user", "content": "hi"}]
    assert seen["body"]["options"] == {"temperature": 0.0, "num_predict": 50}


async def test_ollama_response_translation():
    p = provider(lambda r: httpx.Response(200, json=json.loads((FIX / "chat.json").read_text())))
    resp = await p.complete(req("hi"), "llama3.2:3b")
    assert resp.content == "Hello there!"
    assert resp.finish_reason == "stop"
    assert resp.usage.prompt_tokens == 30
    assert resp.usage.completion_tokens == 4


async def test_ollama_stream_translation():
    lines = (FIX / "stream.ndjson").read_text()
    expected = "".join(json.loads(line)["message"]["content"] for line in lines.splitlines())
    p = provider(lambda r: httpx.Response(200, text=lines))
    chunks = [c async for c in p.stream(req("hi"), "llama3.2:3b")]
    assert "".join(c.delta for c in chunks) == expected == "Hello there!"
    assert chunks[-1].finish_reason == "stop"
    assert chunks[-1].usage.completion_tokens == 4


async def test_ollama_unreachable_is_503_with_hint():
    def handler(r):
        raise httpx.ConnectError("refused")

    with pytest.raises(ProviderUnavailable) as e:
        await provider(handler).complete(req("hi"), "llama3.2:3b")
    assert "ollama serve" in e.value.message


async def test_ollama_timeout():
    def handler(r):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ProviderTimeout):
        await provider(handler).complete(req("hi"), "llama3.2:3b")


async def test_ollama_model_missing_hint():
    p = provider(lambda r: httpx.Response(404, json={"error": "model 'nope:1b' not found"}))
    with pytest.raises(ProviderError) as e:
        await p.complete(req("hi"), "nope:1b")
    assert e.value.status == 404
    assert e.value.retryable is False
    assert "ollama pull nope:1b" in e.value.message


@pytest.mark.live
async def test_ollama_live_roundtrip():
    resp = await OllamaProvider(base_url=URL).complete(req("Say hi"), "llama3.2:3b")
    assert resp.content.strip()
    assert resp.usage.completion_tokens > 0
