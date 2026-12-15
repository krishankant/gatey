import hashlib

from gatey.cli import main
from gatey.keys import KeyStore, VirtualKey
from gatey.store import open_store


def store(tmp_path):
    return KeyStore(open_store(tmp_path / "g.db"), clock=lambda: 1000.0)


def test_create_returns_secret_once_and_stores_hash_only(tmp_path):
    ks = store(tmp_path)
    key, secret = ks.create("app-a", "support", models=["gatey-echo"], rpm=10)
    raw = (tmp_path / "g.db").read_bytes()
    assert secret.encode() not in raw
    row = ks.conn.execute("select hash, team, rpm from keys where id = ?", (key.id,)).fetchone()
    assert row == (hashlib.sha256(secret.encode()).hexdigest(), "support", 10)


def test_secret_and_id_format(tmp_path):
    key, secret = store(tmp_path).create("a", "t")
    assert secret.startswith("gk-") and len(secret) >= 43
    assert key.id.startswith("key_") and len(key.id) == 12


def test_verify_ok_unknown_revoked(tmp_path):
    ks = store(tmp_path)
    key, secret = ks.create("app-a", "support")
    assert ks.verify(secret) == key
    assert ks.verify("gk-nope") is None
    assert ks.revoke(key.id) is True
    assert ks.verify(secret) is None
    assert ks.revoke("key_missing") is False


def test_allows():
    open_key = VirtualKey("k", "n", "t", None, None, None, None)
    narrow = VirtualKey("k", "n", "t", ["gatey-echo"], None, None, None)
    assert open_key.allows("gatey-small")
    assert narrow.allows("gatey-echo") and not narrow.allows("gatey-small")


def test_cli_create_list_revoke(tmp_path, capsys):
    cfg = tmp_path / "g.yaml"
    cfg.write_text(f"state_path: {tmp_path / 'g.db'}\nproviders: {{fake: {{type: fake}}}}\nmodels: {{}}\n")
    main(["keys", "create", "--name", "app-a", "--team", "support", "--models", "gatey-echo,gatey-small", "--rpm", "5", "--config", str(cfg)])
    out = capsys.readouterr().out
    assert "gk-" in out and "shown once" in out
    key_id = next(w for w in out.split() if w.startswith("key_"))
    main(["keys", "list", "--config", str(cfg)])
    listing = capsys.readouterr().out
    assert key_id in listing and "app-a" in listing and "gk-" not in listing
    main(["keys", "revoke", key_id, "--config", str(cfg)])
    main(["keys", "list", "--config", str(cfg)])
    assert "revoked" in capsys.readouterr().out


def test_create_rejects_non_positive_limits(tmp_path):
    import pytest

    ks = store(tmp_path)
    for bad in ({"rpm": 0}, {"tpm": 0}, {"rpm": -5}, {"daily_budget_usd": -1.0}):
        with pytest.raises(ValueError):
            ks.create("a", "t", **bad)
    assert ks.list() == []


def test_cli_create_rpm_zero_is_refused(tmp_path, capsys):
    import pytest

    cfg = tmp_path / "g.yaml"
    cfg.write_text(f"state_path: {tmp_path / 'g.db'}\nproviders: {{fake: {{type: fake}}}}\nmodels: {{}}\n")
    with pytest.raises(SystemExit):
        main(["keys", "create", "--name", "a", "--team", "t", "--rpm", "0", "--config", str(cfg)])
    assert "rpm" in capsys.readouterr().err
