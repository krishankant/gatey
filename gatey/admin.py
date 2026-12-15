"""The admin API: manage keys and read spend over HTTP, behind a separate admin token.

Mounted only when GATEY_ADMIN_TOKEN is set; otherwise /admin/* simply doesn't exist (404).
A virtual key is never an admin token: the two are checked by different code against different secrets.
"""

from __future__ import annotations

import hmac
import time

from dataclasses import asdict
from typing import Any, Callable

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from gatey.errors import GatewayHTTPError
from gatey.keys import KeyStore
from gatey.spend import GROUPS, Ledger, utc_day


class NewKey(BaseModel):
    name: str
    team: str
    models: list[str] | None = None
    rpm: int | None = None
    tpm: int | None = None
    daily_budget_usd: float | None = None


def admin_router(keys: KeyStore, ledger: Ledger, token: str, reload: Callable[[], Any] | None = None) -> APIRouter:
    expected = token.encode()

    async def require_admin(authorization: str | None = Header(default=None)) -> None:
        given = (authorization or "").removeprefix("Bearer ").strip().encode()
        # compare_digest takes the same time wherever the first wrong byte is, so timing leaks nothing
        if not hmac.compare_digest(given, expected):
            raise GatewayHTTPError(401, "invalid admin token", "authentication_error", "invalid_admin_token")

    # Every handler here is async on purpose: FastAPI runs plain `def` handlers in worker threads, and the
    # SQLite connection is shared, so it must only ever be used from the event loop's thread.
    router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

    @router.post("/keys", status_code=201)
    async def create_key(body: NewKey) -> dict:
        try:
            key, secret = keys.create(body.name, body.team, body.models, body.rpm, body.tpm, body.daily_budget_usd)
        except ValueError as e:
            raise GatewayHTTPError(400, str(e), "invalid_request_error", "invalid_key_settings") from None
        return {**describe(key, False), "secret": secret}  # the only time the secret is ever shown

    @router.get("/keys")
    async def list_keys() -> dict:
        return {"data": [describe(k, revoked) for k, revoked in keys.list()]}

    @router.delete("/keys/{key_id}")
    async def revoke_key(key_id: str) -> dict:
        if not keys.revoke(key_id):
            raise GatewayHTTPError(404, f"no active key '{key_id}'", "invalid_request_error", "key_not_found")
        return {"id": key_id, "revoked": True}

    @router.post("/reload")
    async def reload_config() -> JSONResponse:
        result = reload() if reload is not None else None
        if result is None:
            return JSONResponse({"ok": False, "error": "reload is not available", "changed_aliases": []}, status_code=400)
        return JSONResponse(asdict(result), status_code=200 if result.ok else 400)

    @router.get("/spend")
    async def spend(by: str = "team", day: str | None = None) -> dict:
        if by not in GROUPS:
            raise GatewayHTTPError(400, f"by must be one of {', '.join(GROUPS)}", "invalid_request_error")
        rows = ledger.report(by, day or utc_day(time.time()))
        return {"data": [{"group": g, "prompt_tokens": p, "completion_tokens": c, "cost_usd": round(u, 6)} for g, p, c, u in rows]}

    return router


def describe(key, revoked: bool) -> dict:
    return {"id": key.id, "name": key.name, "team": key.team, "models": key.models, "rpm": key.rpm, "tpm": key.tpm,
            "daily_budget_usd": key.daily_budget_usd, "revoked": revoked}
