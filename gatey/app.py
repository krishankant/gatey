"""The gateway: an OpenAI-compatible HTTP API in front of many providers."""

from __future__ import annotations

import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from gatey.config import Config
from gatey.errors import GatewayHTTPError, ProviderError
from gatey.providers.base import Provider
from gatey.streaming import primed, sse_events
from gatey.types import ChatRequest, to_openai


def error_response(err: GatewayHTTPError, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(err.body(), status_code=err.status, headers=headers)


def from_provider_error(e: ProviderError) -> JSONResponse:
    kind = "rate_limit_error" if e.status == 429 else ("invalid_request_error" if e.status < 500 else "api_error")
    headers = {"Retry-After": str(int(e.retry_after + 0.999))} if e.status == 429 and e.retry_after else None
    return error_response(GatewayHTTPError(e.status, e.message, kind), headers)


def create_app(config: Config, providers: dict[str, Provider]) -> FastAPI:
    app = FastAPI(title="gatey")

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        msg = f"invalid request: {where or 'body'}: {first.get('msg', 'malformed')}"
        return error_response(GatewayHTTPError(400, msg, "invalid_request_error"))

    @app.exception_handler(GatewayHTTPError)
    async def gateway_error(_: Request, exc: GatewayHTTPError) -> JSONResponse:
        return error_response(exc)

    @app.exception_handler(ProviderError)
    async def provider_error(_: Request, exc: ProviderError) -> JSONResponse:
        return from_provider_error(exc)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models() -> dict:
        data = [{"id": a, "object": "model", "owned_by": "gatey"} for a in sorted(config.models)]
        return {"object": "list", "data": data}

    @app.post("/v1/chat/completions")
    async def chat(req: ChatRequest):
        alias = config.models.get(req.model)
        if alias is None:
            known = ", ".join(sorted(config.models))
            raise GatewayHTTPError(404, f"unknown model '{req.model}'. Available: {known}", "invalid_request_error", "model_not_found")
        dep = alias.deployments[0]
        provider = providers.get(dep.provider)
        if provider is None:
            env = config.providers[dep.provider].key_env
            raise GatewayHTTPError(503, f"provider '{dep.provider}' is not configured: set {env}", "api_error")
        response_id, created = f"chatcmpl-{uuid.uuid4().hex[:24]}", int(time.time())
        if req.stream:
            chunks = await primed(provider.stream(req, dep.model))
            include_usage = bool((req.stream_options or {}).get("include_usage"))
            events = sse_events(chunks, alias=req.model, response_id=response_id, created=created, include_usage=include_usage)
            return StreamingResponse(events, media_type="text/event-stream")
        resp = await provider.complete(req, dep.model)
        return to_openai(resp, alias=req.model, response_id=response_id, created=created)

    return app
