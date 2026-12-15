import math
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.cache import SemanticCache
from gatey.config import Config
from gatey.embed import FastEmbedder, cosine
from gatey.keys import KeyStore
from gatey.providers.fake import FakeProvider
from gatey.store import open_store
from gatey.types import ChatRequest, ChatResponse, Usage


class StubEmbedder:
    """Fixed vectors for fixed strings: no model download in unit tests."""

    VECTORS = {
        "refund for shoes?": [1.0, 0.0, 0.0],
        "shoe refund?": [0.98, 0.199, 0.0],  # cosine with the first: 0.98
        "refund for jackets?": [0.8, 0.6, 0.0],  # cosine with the first: 0.80
        "unrelated": [0.0, 0.0, 1.0],
    }

    def __init__(self):
        self.seen = []

    def embed(self, texts):
        self.seen.extend(texts)
        out = []
        for t in texts:
            v = self.VECTORS[t]
            n = math.sqrt(sum(x * x for x in v))
            out.append([x / n for x in v])
        return out


def req(*msgs, **kw):
    messages = [{"role": r, "content": c} for r, c in msgs] if isinstance(msgs[0], tuple) else [{"role": "user", "content": msgs[0]}]
    return ChatRequest(model="m", messages=messages, **kw)


RESP = ChatResponse(content="30 days", finish_reason="stop", usage=Usage(prompt_tokens=3, completion_tokens=2))


@pytest.fixture
def cache(tmp_path):
    return SemanticCache(open_store(tmp_path / "g.db"), StubEmbedder())


def test_cosine():
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert cosine([3, 4], [4, 3]) == pytest.approx(24 / 25)


def test_semantic_hit_above_threshold_returns_similarity(cache):
    cache.put("t", "a", req("refund for shoes?"), RESP)
    resp, sim = cache.get("t", "a", req("shoe refund?"), threshold=0.95)
    assert resp == RESP and sim == pytest.approx(0.98, abs=1e-3)


def test_below_threshold_miss(cache):
    cache.put("t", "a", req("refund for shoes?"), RESP)
    assert cache.get("t", "a", req("refund for jackets?"), threshold=0.95) is None
    assert cache.get("t", "a", req("refund for jackets?"), threshold=0.75) is not None  # a low threshold serves the wrong answer


def test_best_match_wins(cache):
    other = ChatResponse(content="other", finish_reason="stop", usage=Usage(prompt_tokens=1, completion_tokens=1))
    cache.put("t", "a", req("refund for jackets?"), other)
    cache.put("t", "a", req("refund for shoes?"), RESP)
    resp, _ = cache.get("t", "a", req("shoe refund?"), threshold=0.5)
    assert resp == RESP


def test_other_team_never_hits(cache):
    cache.put("team-a", "a", req("refund for shoes?"), RESP)
    assert cache.get("team-b", "a", req("refund for shoes?"), threshold=0.5) is None
    assert cache.get("team-a", "other-alias", req("refund for shoes?"), threshold=0.5) is None


def test_only_last_user_message_embedded(cache):
    r = req(("system", "be brief"), ("user", "unrelated"), ("assistant", "ok"), ("user", "refund for shoes?"))
    cache.put("t", "a", r, RESP)
    assert cache.embedder.seen == ["refund for shoes?"]
    # the same last question in a different conversation hits: the cost of embedding only the last message
    assert cache.get("t", "a", req(("system", "be brief"), ("user", "refund for shoes?")), threshold=0.99) is not None


def test_different_system_message_never_hits(cache):
    """Two apps on one alias with different instructions (say, two shops' policies) must not share answers."""
    cache.put("t", "a", req(("system", "shop A: shoes 30 days"), ("user", "refund for shoes?")), RESP)
    assert cache.get("t", "a", req(("system", "shop B: shoes 14 days"), ("user", "refund for shoes?")), threshold=0.5) is None
    assert cache.get("t", "a", req("refund for shoes?"), threshold=0.5) is None


def test_temperature_and_max_tokens_must_match(cache):
    cache.put("t", "a", req("refund for shoes?", max_tokens=50), RESP)
    assert cache.get("t", "a", req("refund for shoes?", max_tokens=60), threshold=0.5) is None
    assert cache.get("t", "a", req("refund for shoes?", max_tokens=50, temperature=0), threshold=0.5) is None
    assert cache.get("t", "a", req("refund for shoes?", max_tokens=50), threshold=0.5) is not None


def test_ttl_expiry(tmp_path):
    now = [1000.0]
    c = SemanticCache(open_store(tmp_path / "g.db"), StubEmbedder(), clock=lambda: now[0])
    c.put("t", "a", req("refund for shoes?"), RESP)
    now[0] += 3601
    assert c.get("t", "a", req("refund for shoes?"), threshold=0.5, ttl_s=3600) is None


def test_app_semantic_hit_header(tmp_path):
    conn = open_store(tmp_path / "g.db")
    config = Config.model_validate(
        {
            "providers": {"fake": {"type": "fake"}},
            "models": {"sem": {"deployments": [{"provider": "fake", "model": "echo"}], "cache": {"mode": "semantic", "threshold": 0.95}}},
            "auth": {"required": True},
        }
    )
    client = TestClient(create_app(config, {"fake": FakeProvider()}, store=conn, embedder=StubEmbedder()))
    _, secret = KeyStore(conn).create("a", "t")

    def post(text):
        return client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {secret}"},
            json={"model": "sem", "messages": [{"role": "user", "content": text}]},
        )

    assert post("refund for shoes?").headers["x-gatey-cache"] == "miss"
    r = post("shoe refund?")
    assert r.headers["x-gatey-cache"] == "hit;similarity=0.980"
    assert r.json()["choices"][0]["message"]["content"] == "fake reply to: refund for shoes?"
    assert post("refund for jackets?").headers["x-gatey-cache"] == "miss"


@pytest.mark.live
def test_fastembed_live():
    e = FastEmbedder(cache_dir=os.environ.get("GATEY_FASTEMBED_CACHE"))
    a, b = e.embed(["How long do I have to return shoes?", "What's the return window for shoes?"])
    assert cosine(a, b) > 0.8


def test_broken_embedding_model_fails_open(caplog):
    from fastapi.testclient import TestClient

    from gatey.app import create_app
    from gatey.config import Config
    from gatey.providers.fake import FakeProvider
    from gatey.store import open_store

    class Broken:
        def embed(self, texts):
            raise RuntimeError("model files missing")

    cfg = Config.model_validate({"providers": {"fake": {"type": "fake"}},
                                 "models": {"s": {"deployments": [{"provider": "fake", "model": "echo"}], "cache": {"mode": "semantic"}}}})
    c = TestClient(create_app(cfg, {"fake": FakeProvider()}, store=open_store(":memory:"), embedder=Broken()))
    r = c.post("/v1/chat/completions", json={"model": "s", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "fake reply to: hi"
    assert r.headers["x-gatey-cache"] == "unavailable"
    assert any("cache unavailable" in rec.message and rec.levelname == "WARNING" for rec in caplog.records)
