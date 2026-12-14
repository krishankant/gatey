import json

import openai
import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.config import Config
from gatey.providers.fake import FakeProvider
from gatey.streaming import sse_events
from gatey.types import StreamChunk

CFG = Config.model_validate(
    {
        "providers": {"fake": {"type": "fake"}},
        "models": {
            "gatey-echo": {"deployments": [{"provider": "fake", "model": "echo"}]},
            "gatey-cut": {"deployments": [{"provider": "fake", "model": "stream_cut"}]},
            "gatey-broken": {"deployments": [{"provider": "fake", "model": "error500"}]},
        },
    }
)


@pytest.fixture
def client():
    return TestClient(create_app(CFG, {"fake": FakeProvider()}))


def stream_lines(client, model="gatey-echo", **extra):
    body = {"model": model, "messages": [{"role": "user", "content": "hi there"}], "stream": True, **extra}
    with client.stream("POST", "/v1/chat/completions", json=body) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        return [line for line in r.iter_lines() if line]


def payloads(lines):
    return [json.loads(line[6:]) for line in lines if line.startswith("data: ") and line != "data: [DONE]"]


def test_stream_echo_sse_and_done(client):
    lines = stream_lines(client)
    events = payloads(lines)
    text = "".join(e["choices"][0]["delta"].get("content", "") for e in events)
    assert text == "fake reply to: hi there"
    assert events[0]["choices"][0]["delta"]["role"] == "assistant"
    assert events[0]["object"] == "chat.completion.chunk"
    assert events[0]["model"] == "gatey-echo"
    assert events[-1]["choices"][0]["finish_reason"] == "stop"
    assert lines[-1] == "data: [DONE]"


def test_openai_sdk_stream(client):
    sdk = openai.OpenAI(base_url="http://testserver/v1", api_key="unused", http_client=client)
    parts = sdk.chat.completions.create(
        model="gatey-echo", messages=[{"role": "user", "content": "hi there"}], stream=True
    )
    text = "".join(c.choices[0].delta.content or "" for c in parts if c.choices)
    assert text == "fake reply to: hi there"


def test_stream_cut_emits_error_event_without_done(client):
    lines = stream_lines(client, model="gatey-cut")
    events = payloads(lines)
    assert "error" in events[-1]
    assert events[-1]["error"]["message"] == "stream cut"
    assert "data: [DONE]" not in lines
    assert "".join(e["choices"][0]["delta"].get("content", "") for e in events[:-1]) == "fake reply"


def test_error_before_first_chunk_is_http_error(client):
    body = {"model": "gatey-broken", "messages": [{"role": "user", "content": "x"}], "stream": True}
    r = client.post("/v1/chat/completions", json=body)
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/json")
    assert "error" in r.json()


def test_include_usage_chunk(client):
    events = payloads(stream_lines(client, stream_options={"include_usage": True}))
    assert events[-1]["choices"] == []
    assert events[-1]["usage"] == {"prompt_tokens": 2, "completion_tokens": 5, "total_tokens": 7}


@pytest.mark.anyio
async def test_upstream_closed_when_consumer_stops():
    state = {"closed": False}

    async def upstream():
        try:
            for i in range(100):
                yield StreamChunk(delta=f"w{i} ")
        finally:
            state["closed"] = True

    events = sse_events(upstream(), alias="a", response_id="id", created=0)
    first = await events.__anext__()
    assert b"w0" in first
    await events.aclose()
    assert state["closed"] is True


@pytest.fixture
def anyio_backend():
    return "asyncio"
