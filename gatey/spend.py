"""What each call cost, who spent it, and daily budgets per key and per team."""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from typing import Callable

from gatey.config import Budgets, Deployment
from gatey.errors import GatewayHTTPError
from gatey.keys import VirtualKey
from gatey.store import transaction
from gatey.types import Usage

GROUPS = {"key": "key_id", "team": "team", "alias": "alias", "deployment": "deployment"}


def cost_usd(dep: Deployment, usage: Usage) -> float:
    """Prices are USD per 1 million tokens, from the deployment that answered."""
    return usage.prompt_tokens * dep.price_in / 1e6 + usage.completion_tokens * dep.price_out / 1e6


def utc_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def seconds_to_utc_midnight(ts: float) -> int:
    return 86400 - int(ts) % 86400


class Ledger:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time):
        self.conn = conn
        self.clock = clock

    def record(
        self,
        key: VirtualKey,
        alias: str,
        dep_key: str,
        usage: Usage,
        cost: float,
        cached: bool = False,
        estimated: bool = False,
    ) -> None:
        now = self.clock()
        with transaction(self.conn):
            self.conn.execute(
                "INSERT INTO spend VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now, utc_day(now), key.id, key.team, alias, dep_key, usage.prompt_tokens, usage.completion_tokens,
                 cost, int(cached), int(estimated)),
            )

    def spent_today(self, key_id: str | None = None, team: str | None = None) -> float:
        column, value = ("key_id", key_id) if key_id is not None else ("team", team)
        row = self.conn.execute(
            f"SELECT COALESCE(SUM(cost_usd), 0) FROM spend WHERE day = ? AND {column} = ?", (utc_day(self.clock()), value)
        ).fetchone()
        return row[0]

    def report(self, by: str, day: str) -> list[tuple[str, int, int, float]]:
        column = GROUPS[by]
        rows = self.conn.execute(
            f"SELECT {column}, SUM(prompt_tokens), SUM(completion_tokens), SUM(cost_usd) FROM spend"
            f" WHERE day = ? GROUP BY {column} ORDER BY SUM(cost_usd) DESC",
            (day,),
        ).fetchall()
        return [tuple(r) for r in rows]


class BudgetExceeded(GatewayHTTPError):
    def __init__(self, which: str, spent: float, cap: float, retry_after: int):
        super().__init__(
            429,
            f"daily budget exceeded for this {which}: spent ${spent:.6f} of ${cap:.6f} today (UTC); resets at 00:00 UTC",
            "insufficient_quota",
            "budget_exceeded",
            headers={"Retry-After": str(retry_after)},
        )


def check_budget(ledger: Ledger, key: VirtualKey, budgets: Budgets) -> None:
    """Runs before the call, so one call can overshoot a budget by at most its own cost."""
    if not budgets.enabled:
        return
    retry = seconds_to_utc_midnight(ledger.clock())
    if key.daily_budget_usd is not None:
        spent = ledger.spent_today(key_id=key.id)
        if spent >= key.daily_budget_usd:
            raise BudgetExceeded("key", spent, key.daily_budget_usd, retry)
    cap = budgets.teams.get(key.team)
    if cap is not None:
        spent = ledger.spent_today(team=key.team)
        if spent >= cap:
            raise BudgetExceeded("team", spent, cap, retry)
