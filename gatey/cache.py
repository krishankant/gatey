"""Response caching: answer a repeated request from storage instead of calling a model.

Cached answers are scoped to a team. One team must never be served another team's answer.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Callable

from gatey.store import transaction
from gatey.types import ChatRequest, ChatResponse


def cache_key(req: ChatRequest) -> str:
    """The same messages and settings always give the same key, whatever order the JSON fields came in."""
    canonical = json.dumps(
        {
            "messages": [m.model_dump() for m in req.messages],
            "temperature": req.temperature,
            "max_tokens": req.max_tokens,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class ExactCache:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time):
        self.conn = conn
        self.clock = clock

    def get(self, team: str, alias: str, req: ChatRequest, ttl_s: float = 3600) -> ChatResponse | None:
        row = self.conn.execute(
            "SELECT response, created FROM cache WHERE team = ? AND alias = ? AND key = ?", (team, alias, cache_key(req))
        ).fetchone()
        if row is None or self.clock() - row[1] > ttl_s:
            return None
        return ChatResponse.model_validate_json(row[0])

    def put(self, team: str, alias: str, req: ChatRequest, resp: ChatResponse) -> None:
        with transaction(self.conn):
            self.conn.execute(
                "INSERT OR REPLACE INTO cache (team, alias, key, embedding, response, created) VALUES (?, ?, ?, NULL, ?, ?)",
                (team, alias, cache_key(req), resp.model_dump_json(), self.clock()),
            )
