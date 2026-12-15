"""gatey's one state file: keys, rate-limit buckets, the spend ledger and the cache, in SQLite."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
    id TEXT PRIMARY KEY, name TEXT, team TEXT, hash TEXT UNIQUE,
    models TEXT, rpm INTEGER, tpm INTEGER, daily_budget_usd REAL,
    created REAL, revoked REAL
);
CREATE TABLE IF NOT EXISTS buckets (
    key_id TEXT, kind TEXT, level REAL, updated REAL, PRIMARY KEY (key_id, kind)
);
CREATE TABLE IF NOT EXISTS spend (
    ts REAL, day TEXT, key_id TEXT, team TEXT, alias TEXT, deployment TEXT,
    prompt_tokens INTEGER, completion_tokens INTEGER, cost_usd REAL,
    cached INTEGER, estimated INTEGER
);
CREATE INDEX IF NOT EXISTS spend_day ON spend (day);
CREATE TABLE IF NOT EXISTS cache (
    team TEXT, alias TEXT, key TEXT, embedding BLOB, response TEXT, created REAL,
    PRIMARY KEY (team, alias, key)
);
"""


def open_store(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer
    conn.execute("PRAGMA busy_timeout=5000")  # wait up to 5 s for another process's write lock
    conn.executescript(SCHEMA)
    return conn


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE takes the write lock up front, so read-then-write is safe across processes."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
