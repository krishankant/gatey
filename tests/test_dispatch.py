import random

import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.config import Config
from gatey.dispatch import Dispatcher
from gatey.errors import ProviderError
from gatey.providers.fake import FakeProvider
from gatey.router import Router
from gatey.streaming import sse_events
from tests.helpers import ScriptedProvider, ok, req

pytestmark = pytest.mark.anyio


def config(models, **rel):
    return Config.model_validate(
        {
            "providers": {"fake": {"type": "fake"}, "s": {"type": "fake"}, "t": {"type": "fake"}},
            "models": models,
            "reliability": {"max_retries": 2, "backoff_base_s": 0.5, "backoff_cap_s": 8, **rel},
        }
    )


class Recorder:
    def __init__(self):
        self.sleeps = []

    async def __call__(self, s):
        self.sleeps.append(s)


def dispatcher(cfg, providers, clock=None):
    rec = Recorder()
    d = Dispatcher(cfg, providers, Router(cfg, rng=random.Random(0)), rng=random.Random(0), sleep=rec, clock=clock or (lambda: 0.0))
    return d, rec


def e500():
    return ProviderError(500, "boom", retryable=True)


ONE = {"m": {"deployments": [{"provider": "s", "model": "x"}]}}


async def test_retry_then_success():
    s = ScriptedProvider([e500(), e500(), ok("fine")])
    d, rec = dispatcher(config(ONE), {"s": s})
    resp, dep, attempts = await d.complete(req("hi", model="m"))
    assert resp.content == "fine"
    assert attempts == 3
    assert len(rec.sleeps) == 2


async def test_gives_up_after_max_retries():
    s = ScriptedProvider([e500(), e500(), e500()])
    d, _ = dispatcher(config(ONE), {"s": s})
    with pytest.raises(ProviderError) as e:
        await d.complete(req("hi", model="m"))
    assert e.value.message == "boom"
    assert len(s.calls) == 3


async def test_non_retryable_skips_to_next_deployment():
    cfg = config({"m": {"deployments": [{"provider": "s", "model": "a", "weight": 10}, {"provider": "t", "model": "b", "weight": 0}]}})
    s = ScriptedProvider([ProviderError(400, "bad", retryable=False)])
    t = ScriptedProvider([ok("from b")])
    d, rec = dispatcher(cfg, {"s": s, "t": t})
    resp, dep, attempts = await d.complete(req("hi", model="m"))
    assert resp.content == "from b" and dep.model == "b" and attempts == 2
    assert rec.sleeps == []


async def test_fallback_alias_used_when_all_fail():
    cfg = config(
        {
            "gatey-broken": {"deployments": [{"provider": "fake", "model": "error500"}], "fallbacks": ["gatey-echo"]},
            "gatey-echo": {"deployments": [{"provider": "fake", "model": "echo"}]},
        }
    )
    d, _ = dispatcher(cfg, {"fake": FakeProvider()})
    resp, dep, attempts = await d.complete(req("hi", model="gatey-broken"))
    assert resp.content == "fake reply to: hi"
    assert dep.key == "fake/echo"
    assert attempts == 4


async def test_timeout_counts_as_failure():
    cfg = config({"m": {"deployments": [{"provider": "fake", "model": "timeout"}]}}, timeout_s=0.05, max_retries=0)
    d, _ = dispatcher(cfg, {"fake": FakeProvider()})
    with pytest.raises(ProviderError) as e:
        await d.complete(req("hi", model="m"))
    assert e.value.status == 504


async def test_retry_after_honoured():
    s = ScriptedProvider([ProviderError(429, "slow down", retryable=True, retry_after=2), ok()])
    d, rec = dispatcher(config(ONE), {"s": s})
    await d.complete(req("hi", model="m"))
    assert rec.sleeps[0] >= 2


async def test_retry_after_above_cap_goes_to_fallback():
    cfg = config({"m": {"deployments": [{"provider": "s", "model": "x"}], "fallbacks": ["f"]}, "f": {"deployments": [{"provider": "t", "model": "y"}]}})
    s = ScriptedProvider([ProviderError(429, "come back in a minute", retryable=True, retry_after=60)])
    t = ScriptedProvider([ok("fallback")])
    d, rec = dispatcher(cfg, {"s": s, "t": t})
    resp, dep, _ = await d.complete(req("hi", model="m"))
    assert resp.content == "fallback"
    assert rec.sleeps == []
    assert len(s.calls) == 1


async def test_open_breaker_skips_deployment():
    cfg = config(
        {"m": {"deployments": [{"provider": "s", "model": "a", "weight": 10}, {"provider": "t", "model": "b", "weight": 0}]}},
        max_retries=0,
        breaker_threshold=1,
    )
    s = ScriptedProvider([e500()])
    t = ScriptedProvider([ok("b1"), ok("b2")])
    d, _ = dispatcher(cfg, {"s": s, "t": t})
    await d.complete(req("hi", model="m"))  # a fails once: its breaker opens
    resp, dep, attempts = await d.complete(req("hi", model="m"))
    assert dep.model == "b" and attempts == 1
    assert len(s.calls) == 1  # a was not called again


async def test_all_open_raises_unavailable():
    cfg = config(ONE, max_retries=0, breaker_threshold=1)
    s = ScriptedProvider([e500()])
    d, _ = dispatcher(cfg, {"s": s})
    with pytest.raises(ProviderError):
        await d.complete(req("hi", model="m"))
    with pytest.raises(ProviderError) as e:
        await d.complete(req("hi", model="m"))
    assert e.value.status == 503
    assert "circuit open" in e.value.message


async def test_missing_provider_is_503_and_falls_through():
    cfg = Config.model_validate(
        {
            "providers": {"anthropic": {"type": "anthropic"}, "fake": {"type": "fake"}},
            "models": {
                "c": {"deployments": [{"provider": "anthropic", "model": "claude-opus-5-5"}], "fallbacks": ["e"]},
                "only": {"deployments": [{"provider": "anthropic", "model": "claude-opus-5-5"}]},
                "e": {"deployments": [{"provider": "fake", "model": "echo"}]},
            },
        }
    )
    d, _ = dispatcher(cfg, {"fake": FakeProvider()})
    resp, dep, _ = await d.complete(req("hi", model="c"))
    assert dep.key == "fake/echo"
    with pytest.raises(ProviderError) as e:
        await d.complete(req("hi", model="only"))
    assert e.value.status == 503 and "ANTHROPIC_API_KEY" in e.value.message


async def test_stream_no_retry_after_first_chunk():
    cfg = config({"m": {"deployments": [{"provider": "fake", "model": "stream_cut"}], "fallbacks": ["f"]}, "f": {"deployments": [{"provider": "s", "model": "y"}]}})
    s = ScriptedProvider([])
    d, _ = dispatcher(cfg, {"fake": FakeProvider(), "s": s})
    chunks, dep, attempts = await d.open_stream(req("hi there", model="m"))
    events = [e async for e in sse_events(chunks, alias="m", response_id="x", created=0)]
    assert b"stream cut" in events[-1]
    assert s.calls == []


async def test_stream_falls_back_before_first_chunk():
    cfg = config({"m": {"deployments": [{"provider": "fake", "model": "error500"}], "fallbacks": ["e"]}, "e": {"deployments": [{"provider": "fake", "model": "echo"}]}})
    d, _ = dispatcher(cfg, {"fake": FakeProvider()})
    chunks, dep, attempts = await d.open_stream(req("hi", model="m"))
    text = "".join([c.delta async for c in chunks])
    assert text == "fake reply to: hi" and dep.key == "fake/echo" and attempts == 4


def test_app_headers():
    cfg = config({"gatey-echo": {"deployments": [{"provider": "fake", "model": "echo"}]}})
    client = TestClient(create_app(cfg, {"fake": FakeProvider()}))
    r = client.post("/v1/chat/completions", json={"model": "gatey-echo", "messages": [{"role": "user", "content": "hi"}]})
    assert r.headers["x-gatey-deployment"] == "fake/echo"
    assert r.headers["x-gatey-attempts"] == "1"


async def test_logs_retry_breaker_and_fallback(caplog):
    caplog.set_level("INFO", logger="gatey")
    cfg = config({"m": {"deployments": [{"provider": "s", "model": "x"}], "fallbacks": ["f"]}, "f": {"deployments": [{"provider": "t", "model": "y"}]}}, max_retries=1, breaker_threshold=2)
    d, _ = dispatcher(cfg, {"s": ScriptedProvider([e500(), e500()]), "t": ScriptedProvider([ok()])})
    await d.complete(req("hi", model="m"))
    text = caplog.text
    assert "retry s/x" in text
    assert "circuit open: s/x" in text
    assert "fallback: m -> f" in text


async def test_no_backoff_sleep_once_breaker_opens():
    cfg = config(
        {"m": {"deployments": [{"provider": "s", "model": "x"}], "fallbacks": ["f"]}, "f": {"deployments": [{"provider": "t", "model": "y"}]}},
        max_retries=2,
        breaker_threshold=1,
    )
    s = ScriptedProvider([e500()])
    d, rec = dispatcher(cfg, {"s": s, "t": ScriptedProvider([ok("fb")])})
    resp, dep, attempts = await d.complete(req("hi", model="m"))
    assert resp.content == "fb" and attempts == 2
    assert rec.sleeps == []  # the breaker opened on the first failure: waiting to retry it is pointless


class MutableClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _trial_setup(trial_outcome):
    clock = MutableClock()
    cfg = config(ONE, max_retries=0, breaker_threshold=1, breaker_cooldown_s=10)
    s = ScriptedProvider([e500(), trial_outcome, ok("later")])
    d, _ = dispatcher(cfg, {"s": s}, clock=clock)
    return d, s, clock


async def test_half_open_trial_with_4xx_does_not_lock_deployment_out():
    d, s, clock = _trial_setup(ProviderError(400, "bad request", retryable=False))
    with pytest.raises(ProviderError):
        await d.complete(req("hi", model="m"))  # opens the breaker
    clock.t = 10
    with pytest.raises(ProviderError) as e:
        await d.complete(req("hi", model="m"))  # trial call: the deployment answered (with a 400)
    assert e.value.status == 400
    resp, _, _ = await d.complete(req("hi", model="m"))  # must not be "circuit open" forever
    assert resp.content == "later"


async def test_cancelled_half_open_trial_releases_the_trial():
    import asyncio

    class Hanging(ScriptedProvider):
        async def complete(self, req, model):
            out = self._next(model)
            if out == "hang":
                await asyncio.Event().wait()
            return out

    clock = MutableClock()
    cfg = config(ONE, max_retries=0, breaker_threshold=1, breaker_cooldown_s=10)
    s = Hanging([e500(), "hang", ok("later")])
    d, _ = dispatcher(cfg, {"s": s}, clock=clock)
    with pytest.raises(ProviderError):
        await d.complete(req("hi", model="m"))
    clock.t = 10
    task = asyncio.create_task(d.complete(req("hi", model="m")))
    await asyncio.sleep(0.01)
    task.cancel()  # the client went away during the trial call
    with pytest.raises(asyncio.CancelledError):
        await task
    resp, _, _ = await d.complete(req("hi", model="m"))
    assert resp.content == "later"
