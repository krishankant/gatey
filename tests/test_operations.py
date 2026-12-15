import asyncio

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.config import load_config
from gatey.keys import KeyStore
from gatey.providers.fake import FakeProvider
from gatey.store import open_store

ADMIN = "adm-" + "z" * 40


def write(path, models, **extra):
    path.write_text(yaml.safe_dump({"providers": {"fake": {"type": "fake"}}, "models": models,
                                    "reliability": {"max_retries": 0, "breaker_threshold": 1}, **extra}))
    return path


def dep(model):
    return {"deployments": [{"provider": "fake", "model": model}]}


@pytest.fixture
def env(tmp_path):
    cfg = write(tmp_path / "gatey.yaml", {"x": dep("echo"), "broken": dep("error500")})
    conn = open_store(tmp_path / "g.db")

    def make(providers=None):
        return TestClient(create_app(load_config(cfg), providers or {"fake": FakeProvider()}, store=conn,
                                     admin_token=ADMIN, config_path=str(cfg)))

    return make, cfg, conn, tmp_path


def ask(client, model="x"):
    return client.post("/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hi"}]})


def reload(client):
    return client.post("/admin/reload", headers={"Authorization": f"Bearer {ADMIN}"})


def test_reload_invalid_keeps_old(env):
    make, cfg, *_ = env
    c = make()
    cfg.write_text(yaml.safe_dump({"providers": {"fake": {"type": "fake"}},
                                   "models": {"a": {**dep("echo"), "fallbacks": ["b"]}, "b": {**dep("echo"), "fallbacks": ["a"]}}}))
    r = reload(c)
    assert r.status_code == 400 and r.json()["ok"] is False and "cycle" in r.json()["error"]
    assert ask(c).status_code == 200 and ask(c, "a").status_code == 404
    cfg.write_text("models: [unclosed")
    assert reload(c).json()["ok"] is False and ask(c).status_code == 200


def test_reload_valid_changes_aliases(env):
    make, cfg, *_ = env
    c = make()
    write(cfg, {"x": dep("echo"), "broken": dep("error500"), "y": dep("echo")})
    r = reload(c)
    assert r.json() == {"ok": True, "error": None, "changed_aliases": ["y"]}
    assert ask(c, "y").status_code == 200
    write(cfg, {"x": dep("error500"), "broken": dep("error500")})
    assert reload(c).json()["changed_aliases"] == ["x", "y"]  # x changed, y removed
    assert ask(c).status_code == 500 and ask(c, "y").status_code == 404


def test_reload_needs_admin_and_a_path(env, tmp_path):
    make, cfg, conn, _ = env
    c = make()
    assert c.post("/admin/reload").status_code == 401
    bare = TestClient(create_app(load_config(cfg), {"fake": FakeProvider()}, store=conn, admin_token=ADMIN))
    assert reload(bare).status_code == 400


def test_reload_keeps_state(env):
    make, cfg, conn, _ = env
    c = make()
    _, _ = KeyStore(conn).create("a", "t")
    assert ask(c, "broken").status_code == 500  # threshold 1: the circuit opens
    spend_before = conn.execute("select count(*) from spend").fetchone()[0]
    write(cfg, {"x": dep("echo"), "broken": dep("error500"), "y": dep("echo")})
    assert reload(c).json()["ok"]
    assert c.app.state.runtime.dispatcher.breakers["fake/error500"].state == "open"
    assert conn.execute("select count(*) from spend").fetchone()[0] == spend_before
    assert len(KeyStore(conn).list()) == 1


@pytest.mark.anyio
async def test_inflight_request_finishes_on_old_config(env):
    make, cfg, *_ = env
    write(cfg, {"x": dep("slow"), "broken": dep("error500")})
    app = make({"fake": FakeProvider(slow_s=0.4)}).app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        inflight = asyncio.create_task(c.post("/v1/chat/completions", json={"model": "x", "messages": [{"role": "user", "content": "hi"}]}))
        await asyncio.sleep(0.1)
        write(cfg, {"x": dep("echo"), "broken": dep("error500")})
        assert app.state.reload().ok
        r = await inflight
        after = await c.post("/v1/chat/completions", json={"model": "x", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and r.headers["x-gatey-deployment"] == "fake/slow"
    assert after.headers["x-gatey-deployment"] == "fake/echo"


def test_readyz_ok_and_failing_store(env):
    make, cfg, conn, _ = env
    c = make()
    assert c.get("/readyz").json() == {"status": "ready", "checks": {"config": "ok", "state_store": "ok"}}
    conn.close()
    r = c.get("/readyz")
    assert r.status_code == 503 and r.json()["checks"]["state_store"].startswith("failed")
    assert c.get("/healthz").status_code == 200


def test_two_processes_share_limits(tmp_path):
    cfg = write(tmp_path / "gatey.yaml", {"x": dep("echo")}, auth={"required": True}, limits={"enabled": True},
                state_path=str(tmp_path / "shared.db"))
    config = load_config(cfg)
    a = TestClient(create_app(config, {"fake": FakeProvider()}, store=open_store(config.state_path)))
    b = TestClient(create_app(config, {"fake": FakeProvider()}, store=open_store(config.state_path)))
    _, secret = KeyStore(open_store(config.state_path)).create("app", "t", rpm=4)
    statuses = [
        (a if i % 2 == 0 else b).post("/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
                                      json={"model": "x", "messages": [{"role": "user", "content": "hi"}]}).status_code
        for i in range(10)
    ]
    assert statuses.count(200) == 4 and statuses.count(429) == 6


def test_readyz_fails_fast_when_the_store_is_locked(env):
    import sqlite3
    import time

    make, cfg, conn, tmp_path = env
    c = make()
    other = sqlite3.connect(tmp_path / "g.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # another process holds the write lock
    try:
        started = time.monotonic()
        r = c.get("/readyz")
        took = time.monotonic() - started
    finally:
        other.execute("ROLLBACK")
    assert r.status_code == 503 and r.json()["checks"]["state_store"] == "failed: locked"
    assert took < 1.5
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000  # normal requests still wait as before
    assert c.get("/readyz").status_code == 200


def test_state_store_down_fails_closed_with_a_clear_503(tmp_path):
    cfg = write(tmp_path / "gatey.yaml", {"x": dep("echo")}, auth={"required": True})
    conn = open_store(tmp_path / "g.db")
    _, secret = KeyStore(conn).create("a", "t")
    c = TestClient(create_app(load_config(cfg), {"fake": FakeProvider()}, store=conn), raise_server_exceptions=False)
    conn.close()
    r = c.post("/v1/chat/completions", headers={"Authorization": f"Bearer {secret}"},
               json={"model": "x", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503 and r.json()["error"]["code"] == "state_unavailable"
    assert secret not in r.text
