import openai
import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.config import Config
from gatey.errors import ConfigError
from gatey.keys import KeyStore
from gatey.providers.fake import FakeProvider
from gatey.store import open_store

MODELS = {
    "gatey-echo": {"deployments": [{"provider": "fake", "model": "echo"}]},
    "gatey-other": {"deployments": [{"provider": "fake", "model": "echo"}]},
}


def cfg(required=True):
    return Config.model_validate({"providers": {"fake": {"type": "fake"}}, "models": MODELS, "auth": {"required": required}})


@pytest.fixture
def env(tmp_path):
    conn = open_store(tmp_path / "g.db")
    ks = KeyStore(conn)
    client = TestClient(create_app(cfg(), {"fake": FakeProvider()}, store=conn))
    return client, ks


def ask(client, secret=None, model="gatey-echo", header=None):
    headers = {"Authorization": header or f"Bearer {secret}"} if (secret or header) else {}
    return client.post("/v1/chat/completions", headers=headers, json={"model": model, "messages": [{"role": "user", "content": "hi"}]})


def test_no_header_401(env):
    r = ask(env[0])
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_api_key"


def test_wrong_scheme_401(env):
    assert ask(env[0], header="Basic abc").status_code == 401


def test_unknown_key_401_does_not_echo_secret(env):
    r = ask(env[0], secret="gk-nope-123")
    assert r.status_code == 401
    assert "gk-nope-123" not in r.text


def test_revoked_key_401(env):
    client, ks = env
    key, secret = ks.create("a", "t")
    ks.revoke(key.id)
    assert ask(client, secret).status_code == 401


def test_valid_key_200(env):
    client, ks = env
    _, secret = ks.create("a", "t")
    assert ask(client, secret).status_code == 200


def test_model_not_allowed_403(env):
    client, ks = env
    _, secret = ks.create("a", "t", models=["gatey-echo"])
    r = ask(client, secret, model="gatey-other")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "model_not_allowed"


def test_models_list_filtered(env):
    client, ks = env
    _, secret = ks.create("a", "t", models=["gatey-echo"])
    r = client.get("/v1/models", headers={"Authorization": f"Bearer {secret}"})
    assert [m["id"] for m in r.json()["data"]] == ["gatey-echo"]
    assert client.get("/v1/models").status_code == 401


def test_healthz_no_key(env):
    assert env[0].get("/healthz").status_code == 200


def test_auth_off_keeps_plan1_behaviour():
    client = TestClient(create_app(cfg(required=False), {"fake": FakeProvider()}))
    assert ask(client).status_code == 200


def test_auth_required_without_store_is_config_error():
    with pytest.raises(ConfigError):
        create_app(cfg(), {"fake": FakeProvider()})


def test_openai_sdk_with_key(env):
    client, ks = env
    _, secret = ks.create("a", "t")
    sdk = openai.OpenAI(base_url="http://testserver/v1", api_key=secret, http_client=client)
    out = sdk.chat.completions.create(model="gatey-echo", messages=[{"role": "user", "content": "hi"}])
    assert out.choices[0].message.content == "fake reply to: hi"
