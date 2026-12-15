import asyncio
import math
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.cli import main
from gatey.config import Config, Deployment
from gatey.keys import KeyStore, VirtualKey
from gatey.providers.fake import FakeProvider
from gatey.spend import BudgetExceeded, Ledger, check_budget, cost_usd, utc_day
from gatey.store import open_store
from gatey.streaming import sse_events
from gatey.types import StreamChunk, Usage


def ts(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def key(id="k1", team="support", budget=None):
    return VirtualKey(id, id, team, None, None, None, budget)


def test_cost_math():
    dep = Deployment(provider="p", model="m", price_in=0.10, price_out=0.40)
    assert cost_usd(dep, Usage(prompt_tokens=1000, completion_tokens=500)) == pytest.approx(0.0003)


def test_utc_day_boundary():
    assert utc_day(ts("2026-12-14T23:59:59")) == "2026-12-14"
    assert utc_day(ts("2026-12-15T00:00:00")) == "2026-12-15"


def test_record_and_report_by_team_and_key(tmp_path):
    led = Ledger(open_store(tmp_path / "g.db"), clock=lambda: ts("2026-12-14T10:00:00"))
    u = Usage(prompt_tokens=10, completion_tokens=5)
    led.record(key("a"), "gatey-small", "ollama/x", u, 0.002)
    led.record(key("a"), "gatey-small", "ollama/x", u, 0.001)
    led.record(key("b"), "gatey-small", "ollama/x", u, 0.004)
    led.record(key("c", team="sales"), "gatey-small", "ollama/x", u, 0.0005)
    assert led.report("key", "2026-12-14") == [("b", 10, 5, 0.004), ("a", 20, 10, pytest.approx(0.003)), ("c", 10, 5, 0.0005)]
    assert led.report("team", "2026-12-14")[0] == ("support", 30, 15, pytest.approx(0.007))
    assert led.spent_today(key_id="a") == pytest.approx(0.003)
    assert led.spent_today(team="support") == pytest.approx(0.007)
    assert led.report("key", "2026-12-15") == []


def test_spend_today_resets_at_utc_midnight(tmp_path):
    now = [ts("2026-12-14T23:59:59")]
    led = Ledger(open_store(tmp_path / "g.db"), clock=lambda: now[0])
    led.record(key("a"), "m", "d", Usage(prompt_tokens=1, completion_tokens=1), 1.0)
    assert led.spent_today(key_id="a") == 1.0
    now[0] = ts("2026-12-15T00:00:00")
    assert led.spent_today(key_id="a") == 0.0


def cfg(teams=None, budgets=True, price=(0.10, 0.40)):
    return Config.model_validate(
        {
            "providers": {"fake": {"type": "fake"}},
            "models": {
                "gatey-echo": {"deployments": [{"provider": "fake", "model": "echo", "price_in": price[0], "price_out": price[1]}]},
                "gatey-cut": {"deployments": [{"provider": "fake", "model": "stream_cut", "price_in": 1, "price_out": 1}]},
                "gatey-broken": {"deployments": [{"provider": "fake", "model": "error500"}], "fallbacks": ["gatey-echo"]},
            },
            "reliability": {"max_retries": 0},
            "auth": {"required": True},
            "budgets": {"enabled": budgets, "teams": teams or {}},
        }
    )


def test_key_budget_blocks_with_retry_after_to_midnight(tmp_path):
    led = Ledger(open_store(tmp_path / "g.db"), clock=lambda: ts("2026-12-14T23:00:00"))
    k = key("a", budget=0.01)
    check_budget(led, k, cfg().budgets)
    led.record(k, "m", "d", Usage(prompt_tokens=1, completion_tokens=1), 0.01)
    with pytest.raises(BudgetExceeded) as e:
        check_budget(led, k, cfg().budgets)
    assert e.value.status == 429 and e.value.code == "budget_exceeded" and e.value.type == "insufficient_quota"
    assert "key" in e.value.message
    assert e.value.headers == {"Retry-After": "3600"}


def test_team_budget_blocks_other_keys_of_team(tmp_path):
    led = Ledger(open_store(tmp_path / "g.db"), clock=lambda: ts("2026-12-14T10:00:00"))
    budgets = cfg(teams={"support": 0.05}).budgets
    led.record(key("a"), "m", "d", Usage(prompt_tokens=1, completion_tokens=1), 0.05)
    with pytest.raises(BudgetExceeded) as e:
        check_budget(led, key("b"), budgets)
    assert "team" in e.value.message
    check_budget(led, key("c", team="sales"), budgets)  # another team is unaffected


def test_budgets_disabled_never_blocks(tmp_path):
    led = Ledger(open_store(tmp_path / "g.db"))
    k = key("a", budget=0.0)
    led.record(k, "m", "d", Usage(prompt_tokens=1, completion_tokens=1), 5)
    check_budget(led, k, cfg(budgets=False).budgets)


# --- through the app ---


@pytest.fixture
def env(tmp_path):
    conn = open_store(tmp_path / "g.db")

    def make(**kw):
        provider = kw.pop("provider", FakeProvider())
        return TestClient(create_app(cfg(**kw), {"fake": provider}, store=conn))

    return make, KeyStore(conn), conn


def post(client, secret, model="gatey-echo", **extra):
    return client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {secret}"},
        json={"model": model, "messages": [{"role": "user", "content": "hi there"}], **extra},
    )


def rows(conn):
    return conn.execute("select key_id, deployment, prompt_tokens, completion_tokens, cost_usd, estimated from spend").fetchall()


def test_app_records_cost_and_header(env):
    make, ks, conn = env
    k, secret = ks.create("a", "support")
    r = post(make(), secret)
    u = r.json()["usage"]
    expected = u["prompt_tokens"] * 0.10 / 1e6 + u["completion_tokens"] * 0.40 / 1e6
    assert r.headers["x-gatey-cost-usd"] == f"{expected:.6f}"
    assert rows(conn) == [(k.id, "fake/echo", u["prompt_tokens"], u["completion_tokens"], pytest.approx(expected), 0)]


def test_check_happens_before_call(env):
    make, ks, conn = env

    class Counting(FakeProvider):
        calls = 0

        async def complete(self, req, model):
            Counting.calls += 1
            return await super().complete(req, model)

    _, secret = ks.create("a", "support", daily_budget_usd=0.0)
    r = post(make(provider=Counting()), secret)
    assert r.status_code == 429 and r.json()["error"]["code"] == "budget_exceeded"
    assert Counting.calls == 0
    assert rows(conn) == []


def test_failed_attempts_cost_zero_answer_costs_full(env):
    make, ks, conn = env
    _, secret = ks.create("a", "support")
    r = post(make(), secret, model="gatey-broken")
    assert r.status_code == 200 and r.headers["x-gatey-deployment"] == "fake/echo"
    assert [row[1] for row in rows(conn)] == ["fake/echo"]


def stream_text(client, secret, model):
    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {secret}"},
        json={"model": model, "stream": True, "messages": [{"role": "user", "content": "hi there"}]},
    ) as r:
        return "".join(r.iter_text())


def test_stream_complete_records_real_usage(env):
    make, ks, conn = env
    _, secret = ks.create("a", "support")
    stream_text(make(), secret, "gatey-echo")
    ((_, dep, p, c, _, est),) = rows(conn)
    assert (dep, est) == ("fake/echo", 0)
    assert c == len("fake reply to: hi there".split())  # the fake counts one token per word


def test_stream_cut_records_estimate(env):
    make, ks, conn = env
    _, secret = ks.create("a", "support")
    body = stream_text(make(), secret, "gatey-cut")
    assert "stream cut" in body
    ((_, dep, p, c, cost, est),) = rows(conn)
    assert (dep, est) == ("fake/stream_cut", 1)
    assert p == math.ceil(len("hi there") / 4)
    assert c == math.ceil(len("fake reply") / 4)
    assert cost == pytest.approx((p + c) / 1e6)


@pytest.mark.anyio
async def test_client_disconnect_records_estimate():
    calls = []

    async def chunks():
        yield StreamChunk(delta="one")
        yield StreamChunk(delta=" two")
        await asyncio.Event().wait()

    events = sse_events(chunks(), alias="a", response_id="r", created=0, on_done=lambda u, t: calls.append((u, t)))
    await events.__anext__()
    await events.aclose()  # the client went away
    assert calls == [(None, "one")]


@pytest.mark.anyio
async def test_on_done_called_exactly_once():
    calls = []

    async def chunks():
        yield StreamChunk(delta="hi", finish_reason="stop", usage=Usage(prompt_tokens=1, completion_tokens=1))

    events = sse_events(chunks(), alias="a", response_id="r", created=0, on_done=lambda u, t: calls.append((u, t)))
    async for _ in events:
        pass
    await events.aclose()
    assert calls == [(Usage(prompt_tokens=1, completion_tokens=1), "hi")]


def test_cli_spend_report(tmp_path, capsys):
    conf = tmp_path / "g.yaml"
    conf.write_text(f"state_path: {tmp_path / 'g.db'}\nproviders: {{fake: {{type: fake}}}}\nmodels: {{}}\n")
    led = Ledger(open_store(tmp_path / "g.db"), clock=lambda: ts("2026-12-14T10:00:00"))
    led.record(key("a"), "gatey-small", "ollama/x", Usage(prompt_tokens=100, completion_tokens=50), 0.0123)
    main(["spend", "--by", "team", "--day", "2026-12-14", "--config", str(conf)])
    out = capsys.readouterr().out
    assert "support" in out and "0.012300" in out and "100" in out
