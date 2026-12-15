"""Virtual keys: the keys gatey gives to apps. Provider keys never leave the gateway."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class VirtualKey:
    id: str
    name: str
    team: str
    models: list[str] | None  # None = every model
    rpm: int | None
    tpm: int | None
    daily_budget_usd: float | None

    def allows(self, alias: str) -> bool:
        return self.models is None or alias in self.models

    def __hash__(self) -> int:
        return hash(self.id)


ANONYMOUS = VirtualKey("anon", "anonymous", "default", None, None, None, None)


def hash_secret(secret: str) -> str:
    # A fast hash is right here: the secret is 32 random bytes, so there's nothing to guess.
    # (Passwords chosen by people need a slow hash such as bcrypt or argon2 instead.)
    return hashlib.sha256(secret.encode()).hexdigest()


def _row_to_key(row: tuple) -> VirtualKey:
    id_, name, team, models, rpm, tpm, budget = row
    return VirtualKey(id_, name, team, json.loads(models) if models else None, rpm, tpm, budget)


COLUMNS = "id, name, team, models, rpm, tpm, daily_budget_usd"


class KeyStore:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time):
        self.conn = conn
        self.clock = clock

    def create(
        self,
        name: str,
        team: str,
        models: list[str] | None = None,
        rpm: int | None = None,
        tpm: int | None = None,
        daily_budget_usd: float | None = None,
    ) -> tuple[VirtualKey, str]:
        """Returns the key and its secret. The secret is never stored or shown again."""
        for name_, value in (("rpm", rpm), ("tpm", tpm)):
            if value is not None and value <= 0:
                raise ValueError(f"{name_} must be a positive number (leave it out for no limit; revoke a key to block it)")
        if daily_budget_usd is not None and daily_budget_usd < 0:
            raise ValueError("budget must be 0 or more (USD per UTC day)")
        secret = "gk-" + secrets.token_urlsafe(32)
        key = VirtualKey("key_" + secrets.token_hex(4), name, team, models, rpm, tpm, daily_budget_usd)
        self.conn.execute(
            "INSERT INTO keys (id, name, team, hash, models, rpm, tpm, daily_budget_usd, created, revoked)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
            (key.id, name, team, hash_secret(secret), json.dumps(models) if models else None, rpm, tpm,
             daily_budget_usd, self.clock()),
        )
        return key, secret

    def verify(self, secret: str) -> VirtualKey | None:
        row = self.conn.execute(
            f"SELECT {COLUMNS} FROM keys WHERE hash = ? AND revoked IS NULL", (hash_secret(secret),)
        ).fetchone()
        return _row_to_key(row) if row else None

    def revoke(self, key_id: str) -> bool:
        cur = self.conn.execute("UPDATE keys SET revoked = ? WHERE id = ? AND revoked IS NULL", (self.clock(), key_id))
        return cur.rowcount == 1

    def list(self) -> list[tuple[VirtualKey, bool]]:
        rows = self.conn.execute(f"SELECT {COLUMNS}, revoked FROM keys ORDER BY created").fetchall()
        return [(_row_to_key(r[:-1]), r[-1] is not None) for r in rows]
