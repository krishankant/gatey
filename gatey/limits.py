"""Rate limits per key: requests per minute and tokens per minute, as token buckets in SQLite."""

from __future__ import annotations

import math
import sqlite3
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, TypeVar

from gatey.config import Config
from gatey.errors import GatewayHTTPError
from gatey.keys import VirtualKey
from gatey.store import transaction
from gatey.types import ChatRequest

T = TypeVar("T")


def bucket_level(level: float, updated: float, now: float, capacity: float, per_minute: float) -> float:
    """The bucket refills at `per_minute` per 60 s, and never holds more than `capacity`."""
    return min(capacity, level + (now - updated) * per_minute / 60)


def estimate_tokens(req: ChatRequest) -> int:
    """A rough rule of thumb: ~4 characters per token for the input, plus the most it may write."""
    return input_tokens(req) + (req.max_tokens or 256)


def input_tokens(req: ChatRequest) -> int:
    return math.ceil(sum(len(m.content) for m in req.messages) / 4)


def estimate_sent(req: ChatRequest, text: str) -> int:
    """Tokens for a stream that ended without usage (cut, or the client left): input + what was sent."""
    return input_tokens(req) + math.ceil(len(text) / 4)


class RateLimited(GatewayHTTPError):
    def __init__(self, kind: str, retry_after: float):
        super().__init__(
            429,
            f"rate limit exceeded ({kind} per minute); retry after {retry_after:.1f}s",
            "rate_limit_error",
            "rate_limit_exceeded",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )
        self.kind = kind
        self.retry_after = retry_after


@dataclass(frozen=True)
class Reservation:
    key_id: str
    estimated_tokens: int
    remaining_requests: int | None
    remaining_tokens: int | None
    tpm: int | None = None  # needed to refill the token bucket when settling

    def headers(self) -> dict[str, str]:
        out = {}
        if self.remaining_requests is not None:
            out["x-ratelimit-remaining-requests"] = str(self.remaining_requests)
        if self.remaining_tokens is not None:
            out["x-ratelimit-remaining-tokens"] = str(self.remaining_tokens)
        return out


class RateLimiter:
    def __init__(self, conn: sqlite3.Connection, config: Config, clock: Callable[[], float] = time.time):
        self.conn = conn
        self.limits = config.limits
        self.clock = clock

    def _read(self, key_id: str, kind: str, capacity: float, now: float) -> float:
        row = self.conn.execute("SELECT level, updated FROM buckets WHERE key_id = ? AND kind = ?", (key_id, kind)).fetchone()
        return capacity if row is None else bucket_level(row[0], row[1], now, capacity, capacity)

    def _write(self, key_id: str, kind: str, level: float, now: float) -> None:
        self.conn.execute("INSERT OR REPLACE INTO buckets VALUES (?, ?, ?, ?)", (key_id, kind, level, now))

    def acquire(self, key: VirtualKey, estimated_tokens: int) -> Reservation | None:
        """Take 1 request and `estimated_tokens` tokens, or raise RateLimited. None: this key is unlimited."""
        rpm = key.rpm if key.rpm is not None else self.limits.default_rpm
        tpm = key.tpm if key.tpm is not None else self.limits.default_tpm
        if rpm is None and tpm is None:
            return None
        with transaction(self.conn):
            now = self.clock()
            req = self._read(key.id, "req", rpm, now) if rpm else None
            tok = self._read(key.id, "tok", tpm, now) if tpm else None
            if req is not None and req < 1:
                raise RateLimited("requests", (1 - req) * 60 / rpm)
            if tok is not None and tok < estimated_tokens and tok < tpm:
                # a request bigger than the whole bucket only waits for a full bucket
                raise RateLimited("tokens", (min(estimated_tokens, tpm) - tok) * 60 / tpm)
            if req is not None:
                req -= 1
                self._write(key.id, "req", req, now)
            if tok is not None:
                tok -= estimated_tokens
                self._write(key.id, "tok", tok, now)
        return Reservation(
            key.id,
            estimated_tokens,
            None if req is None else max(0, math.floor(req)),
            None if tok is None else max(0, math.floor(tok)),
            tpm,
        )

    def settle(self, res: Reservation | None, actual_tokens: int | None) -> None:
        """Correct the estimate: give back what wasn't used (all of it if the call never happened)."""
        if res is None or res.tpm is None:
            return
        refund = res.estimated_tokens - (actual_tokens or 0)
        with transaction(self.conn):
            now = self.clock()
            level = self._read(res.key_id, "tok", res.tpm, now)
            self._write(res.key_id, "tok", min(res.tpm, level + refund), now)


async def settled(limiter: RateLimiter | None, res: Reservation | None, call: Awaitable[T], on_success: bool = True) -> T:
    """Await `call`; settle the reservation on every exit: success, error and cancellation.

    on_success=False: on success, leave settling to someone else (a stream settles when it ends).
    """
    try:
        out = await call
    except BaseException:
        if limiter is not None:
            limiter.settle(res, None)
        raise
    if limiter is not None and on_success:
        usage = getattr(out[0], "usage", None) if isinstance(out, tuple) else None
        limiter.settle(res, usage.total_tokens if usage else None)
    return out
