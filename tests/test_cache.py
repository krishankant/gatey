import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.cache import ExactCache, cache_key
from gatey.config import Config
from gatey.keys import KeyStore
from gatey.providers.fake import FakeProvider
from gatey.store import open_store
from gatey.types import ChatRequest, ChatResponse, Usage


def req(text="hi", **kw):
    return ChatRequest(model="m", messages=[{"role": "user", "content": text}], **kw)


RESP = ChatResponse(content="hello", finish_reason="stop", usage=Usage(prompt_tokens=1, completion_tokens=1))


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def test_same_request_hits(tmp_path):
    c = ExactCache(open_store(tmp_path / "g.db"))
    c.put("t", "a", req(), RESP)
    assert c.get("t", "a", req()) == RESP


def test_different_messages_miss(tmp_path):
    c = ExactCache(open_store(tmp_path / "g.db"))
    c.put("t", "a", req("hi"), RESP)
    assert c.get("t", "a", req("hello")) is None
    assert c.get("t", "a", req("hi", max_tokens=5)) is None
    assert c.get("t", "other-alias", req("hi")) is None


def test_key_order_irrelevant():
    a = ChatRequest.model_validate({"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5})
    b = ChatRequest.model_validate({"max_tokens": 5, "messages": [{"content": "hi", "role": "user"}], "model": "m"})
    assert cache_key(a) == cache_key(b)
    assert len(cache_key(a)) == 64


def test_ttl_expiry(tmp_path):
    clock = Clock()
    c = ExactCache(open_store(tmp_path / "g.db"), clock=clock)
    c.put("t", "a", req(), RESP)
    clock.t += 3599
    assert c.get("t", "a", req(), ttl_s=3600) == RESP
    clock.t += 2
    assert c.get("t", "a", req(), ttl_s=3600) is None


def test_other_team_never_hits(tmp_path):
    c = ExactCache(open_store(tmp_path / "g.db"))
    c.put("team-a", "a", req(), RESP)
    assert c.get("team-b", "a", req()) is None


# --- through the app ---

CFG = {
    "providers": {"fake": {"type": "fake"}},
    "models": {
        "cached": {"deployments": [{"provider": "fake", "model": "echo", "price_in": 1, "price_out": 1}], "cache": {"mode": "exact"}},
        "cached-broken": {"deployments": [{"provider": "fake", "model": "error500"}], "cache": {"mode": "exact"}},
        "plain": {"deployments": [{"provider": "fake", "model": "echo"}]},
    },
    "reliability": {"max_retries": 0},
    "auth": {"required": True},
}


class Counting(FakeProvider):
    def __init__(self):
        self.calls = 0

    async def complete(self, req, model):
        self.calls += 1
        return await super().complete(req, model)


@pytest.fixture
def env(tmp_path):
    conn = open_store(tmp_path / "g.db")
    provider = Counting()
    client = TestClient(create_app(Config.model_validate(CFG), {"fake": provider}, store=conn))
    return client, KeyStore(conn), conn, provider


def post(client, secret, model="cached", **extra):
    return client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {secret}"},
        json={"model": model, "messages": [{"role": "user", "content": "hi"}], **extra},
    )


def test_app_miss_then_hit(env):
    client, ks, _, provider = env
    _, secret = ks.create("a", "t")
    r1, r2 = post(client, secret), post(client, secret)
    assert (r1.headers["x-gatey-cache"], r2.headers["x-gatey-cache"]) == ("miss", "hit")
    assert r2.headers["x-gatey-deployment"] == "cache"
    assert r2.json()["choices"] == r1.json()["choices"]
    assert r2.json()["id"] != r1.json()["id"]
    assert provider.calls == 1


def test_app_other_team_never_hits(env):
    client, ks, _, provider = env
    _, a = ks.create("a", "team-a")
    _, b = ks.create("b", "team-b")
    post(client, a)
    assert post(client, b).headers["x-gatey-cache"] == "miss"
    assert provider.calls == 2


def test_stream_bypasses_cache(env):
    client, ks, conn, _ = env
    _, secret = ks.create("a", "t")
    r = post(client, secret, stream=True)
    assert r.headers["x-gatey-cache"] == "bypass"
    assert conn.execute("select count(*) from cache").fetchone()[0] == 0


def test_temperature_nonzero_bypasses(env):
    client, ks, _, provider = env
    _, secret = ks.create("a", "t")
    post(client, secret, temperature=0.7)
    r = post(client, secret, temperature=0.7)
    assert r.headers["x-gatey-cache"] == "bypass" and provider.calls == 2
    post(client, secret, temperature=0)
    assert post(client, secret, temperature=0).headers["x-gatey-cache"] == "hit"


def test_hit_records_zero_cost_row(env):
    client, ks, conn, _ = env
    _, secret = ks.create("a", "t")
    post(client, secret)
    r = post(client, secret)
    assert r.headers["x-gatey-cost-usd"] == "0.000000"
    assert conn.execute("select deployment, cost_usd, cached from spend order by ts").fetchall()[-1] == ("cache", 0.0, 1)


def test_errors_not_cached(env):
    client, ks, conn, _ = env
    _, secret = ks.create("a", "t")
    assert post(client, secret, model="cached-broken").status_code == 500
    assert conn.execute("select count(*) from cache").fetchone()[0] == 0


def test_uncached_alias_has_no_cache_header(env):
    client, ks, _, _ = env
    _, secret = ks.create("a", "t")
    assert "x-gatey-cache" not in post(client, secret, model="plain").headers
