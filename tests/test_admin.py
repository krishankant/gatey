import hmac

import pytest
from fastapi.testclient import TestClient

from gatey.app import create_app
from gatey.config import Config
from gatey.keys import KeyStore
from gatey.providers.fake import FakeProvider
from gatey.store import open_store

ADMIN = "adm-" + "x" * 40
CFG = {"providers": {"fake": {"type": "fake"}}, "models": {"echo": {"deployments": [{"provider": "fake", "model": "echo"}]}},
       "auth": {"required": True}}


@pytest.fixture
def env(tmp_path):
    conn = open_store(tmp_path / "g.db")

    def make(token=ADMIN):
        return TestClient(create_app(Config.model_validate(CFG), {"fake": FakeProvider()}, store=conn, admin_token=token))

    return make, KeyStore(conn)


def h(token):
    return {"Authorization": f"Bearer {token}"}


def test_admin_404_without_token_env(env):
    make, _ = env
    c = make(token=None)
    assert c.get("/admin/keys", headers=h(ADMIN)).status_code == 404
    assert c.post("/admin/keys", headers=h(ADMIN), json={"name": "a", "team": "t"}).status_code == 404


def test_admin_wrong_token_401(env):
    make, ks = env
    c = make()
    _, virtual = ks.create("a", "t")
    assert c.get("/admin/keys").status_code == 401
    assert c.get("/admin/keys", headers=h("wrong")).status_code == 401
    r = c.get("/admin/keys", headers=h(virtual))  # a virtual key is never an admin token
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_admin_token"
    assert virtual not in r.text and ADMIN not in r.text


def test_admin_compare_is_constant_time(env, monkeypatch):
    make, _ = env
    calls = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    assert make().get("/admin/keys", headers=h(ADMIN)).status_code == 200
    assert calls


def test_admin_create_list_revoke_keys(env):
    make, ks = env
    c = make()
    r = c.post("/admin/keys", headers=h(ADMIN), json={"name": "app-a", "team": "support", "models": ["echo"], "rpm": 5})
    assert r.status_code == 201
    body = r.json()
    assert body["secret"].startswith("gk-") and body["id"].startswith("key_")
    assert ks.verify(body["secret"]).name == "app-a"
    listed = c.get("/admin/keys", headers=h(ADMIN)).json()["data"]
    assert [k["name"] for k in listed] == ["app-a"] and "secret" not in listed[0] and listed[0]["revoked"] is False
    assert c.delete(f"/admin/keys/{body['id']}", headers=h(ADMIN)).json() == {"id": body["id"], "revoked": True}
    assert c.delete(f"/admin/keys/{body['id']}", headers=h(ADMIN)).status_code == 404
    assert c.post("/admin/keys", headers=h(ADMIN), json={"name": "b", "team": "t", "rpm": 0}).status_code == 400


def test_admin_spend(env):
    make, _ = env
    c = make()
    secret = c.post("/admin/keys", headers=h(ADMIN), json={"name": "a", "team": "support"}).json()["secret"]
    c.post("/v1/chat/completions", headers=h(secret), json={"model": "echo", "messages": [{"role": "user", "content": "hi"}]})
    rows = c.get("/admin/spend?by=team", headers=h(ADMIN)).json()["data"]
    assert rows[0]["group"] == "support" and rows[0]["prompt_tokens"] == 1


def test_store_is_only_used_from_the_event_loop_thread(env, monkeypatch):
    """The SQLite connection is shared, so every use must come from one thread (the event loop's),
    never from FastAPI's worker threads, or a write could land inside another request's transaction."""
    import threading

    from gatey.keys import KeyStore
    from gatey.spend import Ledger

    threads = {}

    def spy(cls, name):
        real = getattr(cls, name)

        def wrapper(self, *a, **kw):
            threads.setdefault(name, set()).add(threading.get_ident())
            return real(self, *a, **kw)

        monkeypatch.setattr(cls, name, wrapper)

    for cls, name in ((KeyStore, "verify"), (KeyStore, "create"), (KeyStore, "list"), (KeyStore, "revoke"),
                      (Ledger, "record"), (Ledger, "report")):
        spy(cls, name)
    make, _ = env
    c = make()
    secret = c.post("/admin/keys", headers=h(ADMIN), json={"name": "a", "team": "t"}).json()["secret"]
    c.post("/v1/chat/completions", headers=h(secret), json={"model": "echo", "messages": [{"role": "user", "content": "hi"}]})
    c.get("/admin/keys", headers=h(ADMIN))
    c.get("/admin/spend", headers=h(ADMIN))
    used = set().union(*threads.values())
    assert len(used) == 1, threads
