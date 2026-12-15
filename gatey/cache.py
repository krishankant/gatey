"""Response caching: answer a repeated request from storage instead of calling a model.

Cached answers are scoped to a team. One team must never be served another team's answer.
"""

from __future__ import annotations

import array
import hashlib
import json
import sqlite3
import time
from typing import Callable

from gatey.embed import Embedder, cosine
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


def _settings(req: ChatRequest) -> str:
    """What must match exactly for a semantic hit: the settings and the system instructions."""
    system = [m.content for m in req.messages if m.role == "system"]
    raw = json.dumps({"temperature": req.temperature, "max_tokens": req.max_tokens, "system": system}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def last_user_message(req: ChatRequest) -> str:
    return next((m.content for m in reversed(req.messages) if m.role == "user"), "")


class SemanticCache:
    """Hit when the last user message *means* nearly the same as a cached one.

    Only the last user message is embedded, so the same question asked in a different conversation
    still hits. Lookup is a linear scan of one team's entries for one alias: fine for a course,
    while a production cache would use a vector index.
    """

    def __init__(self, conn: sqlite3.Connection, embedder: Embedder, clock: Callable[[], float] = time.time):
        self.conn = conn
        self.embedder = embedder
        self.clock = clock

    def get(
        self, team: str, alias: str, req: ChatRequest, threshold: float, ttl_s: float = 3600
    ) -> tuple[ChatResponse, float] | None:
        (query,) = self.embedder.embed([last_user_message(req)])
        rows = self.conn.execute(
            "SELECT embedding, response FROM cache WHERE team = ? AND alias = ? AND key LIKE ? AND created >= ?",
            (team, alias, _settings(req) + ":%", self.clock() - ttl_s),
        ).fetchall()
        best: tuple[float, str] | None = None
        for blob, response in rows:
            sim = cosine(query, array.array("f", blob).tolist())
            if sim >= threshold and (best is None or sim > best[0]):
                best = (sim, response)
        return None if best is None else (ChatResponse.model_validate_json(best[1]), best[0])

    def put(self, team: str, alias: str, req: ChatRequest, resp: ChatResponse) -> None:
        text = last_user_message(req)
        (vector,) = self.embedder.embed([text])
        key = _settings(req) + ":" + hashlib.sha256(text.encode()).hexdigest()
        with transaction(self.conn):
            self.conn.execute(
                "INSERT OR REPLACE INTO cache (team, alias, key, embedding, response, created) VALUES (?, ?, ?, ?, ?, ?)",
                (team, alias, key, array.array("f", vector).tobytes(), resp.model_dump_json(), self.clock()),
            )
