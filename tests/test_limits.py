import asyncio
import sqlite3

import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.config import Config
from gatey.keys import KeyStore, VirtualKey
from gatey.limits import RateLimited, RateLimiter, bucket_level, estimate_tokens, settled
from gatey.providers.fake import FakeProvider
from gatey.store import open_store
from gatey.types import ChatRequest


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def cfg(**limits):
    return Config.model_validate(
        {
            "providers": {"fake": {"type": "fake"}},
            "models": {
                "gatey-echo": {"deployments": [{"provider": "fake", "model": "echo"}]},
                "gatey-broken": {"deployments": [{"provider": "fake", "model": "error500"}]},
            },
            "reliability": {"max_retries": 0},
            "limits": {"enabled": True, **limits},
        }
    )


def key(rpm=None, tpm=None, id="k1"):
    return VirtualKey(id, "n", "t", None, rpm, tpm, None)


def tokens_level(conn, key_id="k1"):
    return conn.execute("select level from buckets where key_id = ? and kind = 'tok'", (key_id,)).fetchone()[0]


def test_bucket_level_refills_and_caps():
    assert bucket_level(0, 0, 30, capacity=60, per_minute=60) == 30
    assert bucket_level(0, 0, 600, capacity=60, per_minute=60) == 60


def test_negative_level_refills_but_caps():
    assert bucket_level(-30, 0, 60, capacity=60, per_minute=60) == 30
    assert bucket_level(-30, 0, 6000, capacity=60, per_minute=60) == 60


def test_estimate_tokens():
    req = ChatRequest(model="m", messages=[{"role": "user", "content": "x" * 10}], max_tokens=20)
    assert estimate_tokens(req) == 3 + 20
    assert estimate_tokens(ChatRequest(model="m", messages=[{"role": "user", "content": "abcd"}])) == 1 + 256


def test_rpm_burst_then_429_with_retry_after(tmp_path):
    lim = RateLimiter(open_store(tmp_path / "g.db"), cfg(), clock=Clock())
    for _ in range(3):
        lim.acquire(key(rpm=3), 10)
    with pytest.raises(RateLimited) as e:
        lim.acquire(key(rpm=3), 10)
    assert e.value.kind == "requests"
    assert e.value.retry_after == 20.0
    assert e.value.status == 429 and e.value.code == "rate_limit_exceeded"
    assert e.value.headers == {"Retry-After": "20"}


def test_refill_after_time(tmp_path):
    clock = Clock()
    lim = RateLimiter(open_store(tmp_path / "g.db"), cfg(), clock=clock)
    for _ in range(3):
        lim.acquire(key(rpm=3), 10)
    clock.t += 20
    lim.acquire(key(rpm=3), 10)
    with pytest.raises(RateLimited):
        lim.acquire(key(rpm=3), 10)


def test_tpm_estimate_blocks(tmp_path):
    lim = RateLimiter(open_store(tmp_path / "g.db"), cfg(), clock=Clock())
    lim.acquire(key(tpm=1000), 700)
    with pytest.raises(RateLimited) as e:
        lim.acquire(key(tpm=1000), 500)
    assert e.value.kind == "tokens"
    assert e.value.retry_after == pytest.approx(200 * 60 / 1000)


def test_rejected_acquire_debits_nothing(tmp_path):
    conn = open_store(tmp_path / "g.db")
    lim = RateLimiter(conn, cfg(), clock=Clock())
    lim.acquire(key(rpm=10, tpm=1000), 700)
    with pytest.raises(RateLimited):
        lim.acquire(key(rpm=10, tpm=1000), 500)
    assert tokens_level(conn) == 300
    assert conn.execute("select level from buckets where kind = 'req'").fetchone()[0] == 9


def test_oversized_request_waits_for_full_bucket_only(tmp_path):
    clock = Clock()
    lim = RateLimiter(open_store(tmp_path / "g.db"), cfg(), clock=clock)
    lim.acquire(key(tpm=1000), 5000)  # bigger than the whole bucket, but the bucket is full: allowed
    with pytest.raises(RateLimited) as e:
        lim.acquire(key(tpm=1000), 5000)
    assert e.value.retry_after == pytest.approx(5000 * 60 / 1000)  # from -4000 back to a full 1000


def test_settle_refunds_overestimate(tmp_path):
    conn = open_store(tmp_path / "g.db")
    lim = RateLimiter(conn, cfg(), clock=Clock())
    res = lim.acquire(key(tpm=1000), 300)
    lim.settle(res, 120)
    assert tokens_level(conn) == 880


def test_settle_none_refunds_all(tmp_path):
    conn = open_store(tmp_path / "g.db")
    lim = RateLimiter(conn, cfg(), clock=Clock())
    res = lim.acquire(key(tpm=1000), 300)
    lim.settle(res, None)
    assert tokens_level(conn) == 1000


def test_unlimited_key_returns_none(tmp_path):
    lim = RateLimiter(open_store(tmp_path / "g.db"), cfg(), clock=Clock())
    assert lim.acquire(key(), 10) is None
    lim.settle(None, 5)  # no-op


def test_config_default_applies_and_key_overrides(tmp_path):
    lim = RateLimiter(open_store(tmp_path / "g.db"), cfg(default_rpm=1), clock=Clock())
    lim.acquire(key(id="a"), 1)
    with pytest.raises(RateLimited):
        lim.acquire(key(id="a"), 1)
    lim.acquire(key(rpm=2, id="b"), 1)
    lim.acquire(key(rpm=2, id="b"), 1)


def test_two_connections_share_buckets(tmp_path):
    path = tmp_path / "g.db"
    clock = Clock()
    a = RateLimiter(open_store(path), cfg(), clock=clock)
    b = RateLimiter(open_store(path), cfg(), clock=clock)
    a.acquire(key(rpm=2), 1)
    b.acquire(key(rpm=2), 1)
    with pytest.raises(RateLimited):
        a.acquire(key(rpm=2), 1)
    with pytest.raises(RateLimited):
        b.acquire(key(rpm=2), 1)


@pytest.mark.anyio
async def test_settle_on_cancel(tmp_path):
    conn = open_store(tmp_path / "g.db")
    lim = RateLimiter(conn, cfg(), clock=Clock())
    res = lim.acquire(key(tpm=1000), 300)

    async def hang():
        await asyncio.Event().wait()

    task = asyncio.create_task(settled(lim, res, hang()))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert tokens_level(conn) == 1000


# --- through the app ---


@pytest.fixture
def app_env(tmp_path):
    conn = open_store(tmp_path / "g.db")
    config = cfg()
    config.auth.required = True
    ks = KeyStore(conn)
    return TestClient(create_app(config, {"fake": FakeProvider()}, store=conn)), ks, conn


def post(client, secret, model="gatey-echo"):
    return client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {secret}"},
        json={"model": model, "max_tokens": 50, "messages": [{"role": "user", "content": "hi"}]},
    )


def test_app_429_headers(app_env):
    client, ks, _ = app_env
    _, secret = ks.create("a", "t", rpm=2, tpm=10_000)
    r1, r2, r3 = (post(client, secret) for _ in range(3))
    assert [r.status_code for r in (r1, r2, r3)] == [200, 200, 429]
    assert int(r1.headers["x-ratelimit-remaining-requests"]) == 1
    assert int(r2.headers["x-ratelimit-remaining-requests"]) == 0
    assert "x-ratelimit-remaining-tokens" in r1.headers
    assert int(r3.headers["retry-after"]) >= 1
    assert r3.json()["error"]["code"] == "rate_limit_exceeded"


def test_app_settles_real_usage(app_env):
    client, ks, conn = app_env
    key_, secret = ks.create("a", "t", tpm=10_000)
    r = post(client, secret)
    used = r.json()["usage"]["total_tokens"]
    assert tokens_level(conn, key_.id) == pytest.approx(10_000 - used, abs=1)


def test_settle_on_provider_error(app_env):
    client, ks, conn = app_env
    key_, secret = ks.create("a", "t", tpm=10_000)
    assert post(client, secret, model="gatey-broken").status_code == 500
    assert tokens_level(conn, key_.id) == pytest.approx(10_000, abs=1)


def test_stream_settles_real_usage(app_env):
    client, ks, conn = app_env
    key_, secret = ks.create("a", "t", tpm=10_000)
    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {secret}"},
        json={"model": "gatey-echo", "stream": True, "max_tokens": 50, "messages": [{"role": "user", "content": "hi"}]},
    ) as r:
        "".join(r.iter_text())
    assert tokens_level(conn, key_.id) > 10_000 - 50  # the estimate (51) was settled to the real, smaller usage


def test_config_rejects_zero_default_limits():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        cfg(default_rpm=0)
    with pytest.raises(ValidationError):
        cfg(default_tpm=0)
