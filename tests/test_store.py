import sqlite3

import pytest

from gatey.store import open_store, transaction


def test_open_creates_tables_and_dir(tmp_path):
    conn = open_store(tmp_path / "a" / "b" / "g.db")
    names = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
    assert {"keys", "buckets", "spend", "cache"} <= names


def test_transaction_rolls_back_on_error(tmp_path):
    conn = open_store(tmp_path / "g.db")
    with pytest.raises(RuntimeError):
        with transaction(conn):
            conn.execute("insert into buckets values ('k', 'req', 1.0, 0.0)")
            raise RuntimeError("boom")
    assert conn.execute("select count(*) from buckets").fetchone()[0] == 0


def test_transaction_commits(tmp_path):
    path = tmp_path / "g.db"
    conn = open_store(path)
    with transaction(conn):
        conn.execute("insert into buckets values ('k', 'req', 1.0, 0.0)")
    assert sqlite3.connect(path).execute("select count(*) from buckets").fetchone()[0] == 1
