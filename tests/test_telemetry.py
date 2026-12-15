import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.config import Config
from gatey.dispatch import Attempt
from gatey.keys import KeyStore
from gatey.providers.fake import FakeProvider
from gatey.store import open_store

SECRET_PROVIDER_KEY = "sk-ant-MARKER-provider-key-123"
CONTENT_MARKER = "purple-elephant-7731"


def cfg(tmp_path, **obs):
    return Config.model_validate(
        {
            "providers": {"fake": {"type": "fake"}, "anthropic": {"type": "anthropic", "api_key_env": "GATEY_TEST_ANTHROPIC"}},
            "models": {
                "echo": {"deployments": [{"provider": "fake", "model": "echo", "price_in": 1, "price_out": 1}]},
                "broken": {"deployments": [{"provider": "fake", "model": "error500"}]},
                "cut": {"deployments": [{"provider": "fake", "model": "stream_cut"}]},
                "slow": {"deployments": [{"provider": "fake", "model": "slow"}]},
                "primary-broken": {"deployments": [{"provider": "fake", "model": "error500"}], "fallbacks": ["echo"]},
            },
            "reliability": {"max_retries": 2, "backoff_base_s": 0.001, "backoff_cap_s": 0.002, "breaker_threshold": 3},
            "auth": {"required": True},
            "limits": {"enabled": True},
            "observability": {
                "enabled": True,
                "log_path": str(tmp_path / "requests.jsonl"),
                "trace_path": str(tmp_path / "spans.jsonl"),
                **obs,
            },
        }
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GATEY_TEST_ANTHROPIC", SECRET_PROVIDER_KEY)
    conn = open_store(tmp_path / "g.db")

    def make(**obs):
        return TestClient(create_app(cfg(tmp_path, **obs), {"fake": FakeProvider()}, store=conn))

    ks = KeyStore(conn)
    return make, ks, tmp_path


def post(client, secret, model="echo", text="hi", **extra):
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    return client.post("/v1/chat/completions", headers=headers, json={"model": model, "messages": [{"role": "user", "content": text}], **extra})


def lines(path):
    return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []


def spans(tmp_path):
    return lines(tmp_path / "spans.jsonl")


def test_one_log_line_per_request(env):
    make, ks, tmp = env
    client = make()
    _, secret = ks.create("a", "support", rpm=1)
    post(client, secret)  # 200
    post(client, None)  # 401
    post(client, secret, model="nope")  # 404
    post(client, secret)  # 429 (rpm 1; the 404 never reached the limiter)
    log = lines(tmp / "requests.jsonl")
    assert [(l["status"], l["error_code"]) for l in log] == [
        (200, None), (401, "invalid_api_key"), (404, "model_not_found"), (429, "rate_limit_exceeded")
    ]
    ok = log[0]
    assert ok["alias"] == "echo" and ok["deployment"] == "fake/echo" and ok["attempts"] == 1
    assert ok["team"] == "support" and ok["prompt_tokens"] == 1 and ok["cost_usd"] > 0
    assert ok["latency_s"] >= 0 and ok["request_id"]


def test_provider_error_logged(env):
    make, ks, tmp = env
    _, secret = ks.create("a", "t")
    assert post(make(), secret, model="broken").status_code == 500
    (l,) = lines(tmp / "requests.jsonl")
    assert l["status"] == 500 and l["attempts"] == 3


def test_spans_parent_and_attempts(env):
    make, ks, tmp = env
    _, secret = ks.create("a", "t")
    r = post(make(), secret, model="primary-broken")
    assert r.status_code == 200
    sp = spans(tmp)
    (req,) = [s for s in sp if s["name"] == "chat primary-broken"]
    attempts = [s for s in sp if s["parent_id"] == req["context"]["span_id"]]
    assert [s["name"] for s in attempts] == ["chat error500", "chat error500", "chat error500", "chat echo"]
    assert [s["attributes"]["gatey.outcome"] for s in attempts] == ["error", "error", "error", "ok"]
    assert "gatey.retry_delay_s" in attempts[0]["attributes"] and "gatey.retry_delay_s" in attempts[1]["attributes"]
    assert "gatey.retry_delay_s" not in attempts[2]["attributes"]  # that failure opened the circuit
    assert attempts[0]["attributes"]["error.type"] == "500"
    assert req["kind"] == "SpanKind.SERVER" and attempts[0]["kind"] == "SpanKind.CLIENT"
    assert req["attributes"]["gatey.request_id"] == r.headers["x-request-id"]


def test_genai_attribute_names(env):
    make, ks, tmp = env
    _, secret = ks.create("a", "t")
    body = post(make(), secret).json()
    (att,) = [s for s in spans(tmp) if s["kind"] == "SpanKind.CLIENT"]
    a = att["attributes"]
    assert a["gen_ai.operation.name"] == "chat"
    assert a["gen_ai.provider.name"] == "gatey.fake"
    assert a["gen_ai.request.model"] == "echo"
    assert a["gen_ai.usage.input_tokens"] == body["usage"]["prompt_tokens"]
    assert a["gen_ai.usage.output_tokens"] == body["usage"]["completion_tokens"]


def test_stream_span_closes_at_end(env):
    make, ks, tmp = env
    _, secret = ks.create("a", "t")
    with make().stream(
        "POST", "/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
        json={"model": "echo", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    ) as r:
        "".join(r.iter_text())
    (l,) = lines(tmp / "requests.jsonl")
    assert l["stream"] is True and l["completion_tokens"] == 4 and l["status"] == 200
    (req,) = [s for s in spans(tmp) if s["kind"] == "SpanKind.SERVER"]
    assert req["attributes"]["gen_ai.usage.output_tokens"] == 4


def test_stream_cut_logged_as_incomplete(env):
    make, ks, tmp = env
    _, secret = ks.create("a", "t")
    with make().stream(
        "POST", "/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
        json={"model": "cut", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    ) as r:
        "".join(r.iter_text())
    (l,) = lines(tmp / "requests.jsonl")
    assert l["error_code"] == "stream_incomplete"


@pytest.mark.anyio
async def test_cancelled_request_still_logged(env):
    import httpx

    make, ks, tmp = env
    _, secret = ks.create("a", "t")
    app = make().app
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        task = asyncio.create_task(post_async(c, secret))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    (l,) = lines(tmp / "requests.jsonl")
    assert l["error_code"] == "client_disconnected" and l["alias"] == "slow"


async def post_async(c, secret):
    return await c.post(
        "/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
        json={"model": "slow", "messages": [{"role": "user", "content": "hi"}]},
    )


def test_request_id_echo_and_generate(env):
    make, ks, tmp = env
    client = make()
    _, secret = ks.create("a", "t")
    r = client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {secret}", "x-request-id": "abc-123"},
                    json={"model": "echo", "messages": [{"role": "user", "content": "hi"}]})
    assert r.headers["x-request-id"] == "abc-123"
    r2 = client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {secret}", "x-request-id": "x" * 300},
                     json={"model": "echo", "messages": [{"role": "user", "content": "hi"}]})
    assert r2.headers["x-request-id"] != "x" * 300 and len(r2.headers["x-request-id"]) <= 64
    assert [l["request_id"] for l in lines(tmp / "requests.jsonl")] == ["abc-123", r2.headers["x-request-id"]]


def test_metrics_counts(env):
    make, ks, tmp = env
    client = make()
    _, secret = ks.create("a", "support")
    post(client, secret)
    post(client, secret)
    post(client, secret, model="broken")
    m = client.get("/metrics").text
    assert 'gatey_requests_total{alias="echo",status="200"} 2.0' in m
    assert 'gatey_requests_total{alias="broken",status="500"} 1.0' in m
    assert 'gatey_provider_attempts_total{deployment="fake/error500",outcome="error"} 3.0' in m
    assert 'gatey_circuit_open{deployment="fake/error500"} 1.0' in m
    assert 'gatey_cost_usd_total{team="support"}' in m
    assert "key_" not in m  # no key ids in labels


def test_metrics_off_by_default(tmp_path):
    config = Config.model_validate({"providers": {"fake": {"type": "fake"}}, "models": {}})
    assert TestClient(create_app(config, {"fake": FakeProvider()})).get("/metrics").status_code == 404


def test_no_secrets_or_content_in_any_sink(env):
    make, ks, tmp = env
    client = make()
    _, secret = ks.create("a", "t", rpm=3)
    post(client, secret, text=CONTENT_MARKER)  # 200
    post(client, "gk-" + "Z" * 43, text=CONTENT_MARKER)  # 401 with a wrong key
    post(client, secret, model="broken", text=CONTENT_MARKER)  # 500
    with client.stream("POST", "/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
                       json={"model": "cut", "stream": True, "messages": [{"role": "user", "content": CONTENT_MARKER}]}) as r:
        "".join(r.iter_text())
    post(client, secret, text=CONTENT_MARKER)  # 429
    sinks = (tmp / "requests.jsonl").read_text() + (tmp / "spans.jsonl").read_text() + client.get("/metrics").text
    for marker in (secret, "gk-" + "Z" * 43, SECRET_PROVIDER_KEY, CONTENT_MARKER):
        assert marker not in sinks


def test_capture_content_opt_in(env):
    make, ks, tmp = env
    client = make(capture_content=True)
    _, secret = ks.create("a", "t")
    post(client, secret, text=CONTENT_MARKER)
    s = (tmp / "spans.jsonl").read_text()
    assert CONTENT_MARKER in s and "gen_ai.input.messages" in s and "gen_ai.output.messages" in s
    assert secret not in s and CONTENT_MARKER not in (tmp / "requests.jsonl").read_text()


def test_attempt_dataclass():
    a = Attempt("echo", "fake/echo", 1, 1.0, 2.0, "ok", None, None)
    assert a.outcome == "ok"


def test_spans_name_the_service_and_costs_are_rounded(env):
    make, ks, tmp = env
    _, secret = ks.create("a", "t")
    client = make()
    for _ in range(3):
        post(client, secret, text="one two three four five six seven")
    sp = spans(tmp)
    assert {s["resource"]["attributes"]["service.name"] for s in sp} == {"gatey"}
    for line in lines(tmp / "requests.jsonl"):
        assert line["cost_usd"] == round(line["cost_usd"], 8)
        assert len(repr(line["cost_usd"])) <= 12
