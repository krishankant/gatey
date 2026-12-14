import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.config import Config
from gatey.providers.fake import FakeProvider

CFG = Config.model_validate(
    {
        "providers": {"fake": {"type": "fake"}, "anthropic": {"type": "anthropic", "api_key_env": "ANTHROPIC_API_KEY"}},
        "models": {
            "gatey-echo": {"deployments": [{"provider": "fake", "model": "echo"}]},
            "gatey-broken": {"deployments": [{"provider": "fake", "model": "error500"}]},
            "gatey-claude": {"deployments": [{"provider": "anthropic", "model": "claude-haiku-4-5"}]},
        },
    }
)


@pytest.fixture
def client():
    return TestClient(create_app(CFG, {"fake": FakeProvider()}))


def ask(client, model="gatey-echo", text="hi", **extra):
    return client.post("/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": text}], **extra})


def test_chat_echo_openai_shape(client):
    r = ask(client)
    assert r.status_code == 200
    body = r.json()
    assert body["choices"][0]["message"]["content"] == "fake reply to: hi"
    assert body["model"] == "gatey-echo"
    assert body["object"] == "chat.completion"


def test_openai_sdk_works_unchanged(client):
    sdk = openai.OpenAI(base_url="http://testserver/v1", api_key="unused", http_client=client)
    out = sdk.chat.completions.create(model="gatey-echo", messages=[{"role": "user", "content": "hi"}])
    assert out.choices[0].message.content == "fake reply to: hi"
    assert out.usage.total_tokens == 5


def test_unknown_alias_404(client):
    r = ask(client, model="gatey-typo")
    assert r.status_code == 404
    err = r.json()["error"]
    assert err["code"] == "model_not_found"
    assert "gatey-echo" in err["message"]


def test_bad_body_400(client):
    r = client.post("/v1/chat/completions", json={"model": "gatey-echo"})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"


def test_not_json_400(client):
    r = client.post("/v1/chat/completions", content=b"not json", headers={"content-type": "application/json"})
    assert r.status_code == 400


def test_provider_500_maps_to_500_error_body(client):
    r = ask(client, model="gatey-broken")
    assert r.status_code == 500
    assert "internal server error" in r.json()["error"]["message"]


def test_missing_provider_503_names_env_var(client):
    r = ask(client, model="gatey-claude")
    assert r.status_code == 503
    assert "ANTHROPIC_API_KEY" in r.json()["error"]["message"]


def test_models_lists_aliases(client):
    r = client.get("/v1/models")
    assert [m["id"] for m in r.json()["data"]] == ["gatey-broken", "gatey-claude", "gatey-echo"]


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}
