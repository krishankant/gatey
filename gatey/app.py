"""The gateway: an OpenAI-compatible HTTP API in front of many providers."""

from __future__ import annotations

import logging
import sqlite3
import time
import uuid

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse

from gatey.auth import authenticate
from gatey.admin import admin_router
from gatey.bodylimit import BodyLimitMiddleware
from gatey.cache import ExactCache, SemanticCache
from gatey.embed import Embedder, FastEmbedder
from gatey.config import Config
from gatey.dispatch import Dispatcher
from gatey.errors import ConfigError, GatewayHTTPError, ProviderError
from gatey.guardrails import GuardrailUnavailable, InjectionSuspected, Moderator, OutputBlocked, injection_score, redact
from gatey.keys import ANONYMOUS, KeyStore, VirtualKey
from gatey.limits import RateLimiter, estimate_sent, estimate_tokens, input_tokens, settled
from gatey.spend import Ledger, check_budget, cost_usd
from gatey.telemetry import Telemetry, TelemetryMiddleware, current
from gatey.types import Usage
from gatey.providers.base import Provider
from gatey.router import Router
from gatey.streaming import sse_events
from gatey.types import ChatRequest, Message, to_openai


def error_response(err: GatewayHTTPError, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(err.body(), status_code=err.status, headers=headers)


def from_provider_error(e: ProviderError) -> JSONResponse:
    kind = "rate_limit_error" if e.status == 429 else ("invalid_request_error" if e.status < 500 else "api_error")
    headers = {"Retry-After": str(int(e.retry_after + 0.999))} if e.status == 429 and e.retry_after else None
    return error_response(GatewayHTTPError(e.status, e.message, kind), headers)


def trace_headers(deployment: str, attempts: int) -> dict[str, str]:
    """Tell the client which deployment answered and how many tries it took."""
    return {"x-gatey-deployment": deployment, "x-gatey-attempts": str(attempts)}


log = logging.getLogger("gatey.guardrails")


def create_app(
    config: Config,
    providers: dict[str, Provider],
    dispatcher: Dispatcher | None = None,
    store: sqlite3.Connection | None = None,
    embedder: Embedder | None = None,
    moderator: Moderator | None = None,
    admin_token: str | None = None,
) -> FastAPI:
    app = FastAPI(title="gatey")
    dispatcher = dispatcher or Dispatcher(config, providers, Router(config))
    if config.auth.required and store is None:
        raise ConfigError("auth.required is set, but no state store was given")
    if config.limits.enabled and store is None:
        raise ConfigError("limits.enabled is set, but no state store was given")
    keys = KeyStore(store) if store is not None else None
    if config.budgets.enabled and store is None:
        raise ConfigError("budgets.enabled is set, but no state store was given")
    limiter = RateLimiter(store, config) if config.limits.enabled else None
    ledger = Ledger(store) if store is not None else None
    if any(a.cache for a in config.models.values()) and store is None:
        raise ConfigError("a model alias has a cache, but no state store was given")
    exact_cache = ExactCache(store) if store is not None else None
    if admin_token and store is None:
        raise ConfigError("GATEY_ADMIN_TOKEN is set, but no state store was given")
    if config.limits.max_body_bytes:
        app.add_middleware(BodyLimitMiddleware, max_bytes=config.limits.max_body_bytes)
    telemetry = Telemetry(config, dispatcher.breakers) if config.observability.enabled else None
    if telemetry is not None:
        dispatcher.on_attempt = telemetry.on_attempt
        app.add_middleware(TelemetryMiddleware, telemetry=telemetry)
    semantic = any(a.cache and a.cache.mode == "semantic" for a in config.models.values())
    semantic_cache = SemanticCache(store, embedder or FastEmbedder()) if semantic and store is not None else None

    def caller(request: Request) -> VirtualKey:
        """Every /v1 route depends on this: the key making the call (anonymous when auth is off)."""
        if not config.auth.required:
            return ANONYMOUS
        return authenticate(request.headers.get("authorization"), keys)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        msg = f"invalid request: {where or 'body'}: {first.get('msg', 'malformed')}"
        return error_response(GatewayHTTPError(400, msg, "invalid_request_error"))

    @app.exception_handler(GatewayHTTPError)
    async def gateway_error(_: Request, exc: GatewayHTTPError) -> JSONResponse:
        current().error_code = exc.code or exc.type
        return error_response(exc, exc.headers)

    @app.exception_handler(ProviderError)
    async def provider_error(_: Request, exc: ProviderError) -> JSONResponse:
        current().error_code = f"provider_{exc.status}"
        return from_provider_error(exc)

    if admin_token:
        app.include_router(admin_router(keys, ledger, admin_token))

    if telemetry is not None:

        @app.get("/metrics")
        async def metrics() -> Response:
            return Response(telemetry.metrics_text(), media_type="text/plain; version=0.0.4")

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models(key: VirtualKey = Depends(caller)) -> dict:
        data = [{"id": a, "object": "model", "owned_by": "gatey"} for a in sorted(config.models) if key.allows(a)]
        return {"object": "list", "data": data}

    @app.post("/v1/chat/completions")
    async def chat(req: ChatRequest, key: VirtualKey = Depends(caller)):
        alias = config.models.get(req.model)
        if alias is None or not key.allows(req.model):
            known = ", ".join(a for a in sorted(config.models) if key.allows(a))
            if alias is None:
                raise GatewayHTTPError(404, f"unknown model '{req.model}'. Available: {known}", "invalid_request_error", "model_not_found")
            raise GatewayHTTPError(403, f"this key may not use '{req.model}'. Allowed: {known}", "permission_error", "model_not_allowed")
        rec = current()  # what observability will record about this request
        rec.alias, rec.key_id, rec.team, rec.stream = req.model, key.id, key.team, req.stream
        guard = alias.guardrails
        notes: list[str] = []  # what the guardrails did, for the x-gatey-guardrail header and the record
        if guard is not None and guard.redact_pii:
            found: set[str] = set()
            messages = []
            for m in req.messages:
                text, kinds = redact(m.content)
                found.update(kinds)
                messages.append(m.model_copy(update={"content": text}))
            req = req.model_copy(update={"messages": messages})
            if found:
                notes.append("redacted:" + ",".join(sorted(found)))
        if guard is not None and guard.injection != "off":
            score = max((injection_score(m.content) for m in req.messages if m.role == "user"), default=0.0)
            if score >= guard.injection_threshold:
                if guard.injection == "block":
                    rec.guardrail = f"injection-blocked;score={score:.2f}"
                    raise InjectionSuspected(score)
                notes.append(f"injection-flagged;score={score:.2f}")
        rec.guardrail = "; ".join(notes) or None
        if config.observability.capture_content:
            rec.input_messages = [m.model_dump() for m in req.messages]  # after redaction: telemetry never sees what was removed

        async def moderate(answer: str) -> None:
            """The post-check: raises OutputBlocked, or GuardrailUnavailable when failing closed."""
            mod = moderator or Moderator(providers, guard.moderation_model)
            try:
                verdict = await mod.check([*req.messages, Message(role="assistant", content=answer)])
            except Exception as e:  # unreachable, timed out, or an unreadable reply
                if not guard.fail_open:
                    rec.guardrail = "; ".join([*notes, "moderation-unavailable"])
                    raise GuardrailUnavailable(type(e).__name__) from None
                log.warning("moderation unavailable (%s); sending the answer unchecked because fail_open is set", type(e).__name__)
                notes.append("moderation-skipped")
            else:
                if not verdict.safe:
                    rec.guardrail = "; ".join([*notes, "output-blocked:" + ",".join(verdict.categories)])
                    raise OutputBlocked(verdict.categories)
            rec.guardrail = "; ".join(notes) or None

        def guard_headers() -> dict[str, str]:
            return {"x-gatey-guardrail": "; ".join(notes)} if notes else {}
        response_id, created = f"chatcmpl-{uuid.uuid4().hex[:24]}", int(time.time())
        res = limiter.acquire(key, estimate_tokens(req)) if limiter else None
        limit_headers = res.headers() if res else {}
        if ledger is not None:
            try:
                check_budget(ledger, key, config.budgets)
            except BaseException:
                if limiter:
                    limiter.settle(res, None)  # the call never happens: give the tokens back
                raise
        cacheable = alias.cache is not None and not req.stream and not req.temperature
        cache_headers = {} if alias.cache is None else {"x-gatey-cache": "miss" if cacheable else "bypass"}
        rec.cache = cache_headers.get("x-gatey-cache")
        if cacheable:
            if alias.cache.mode == "semantic":
                found = semantic_cache.get(key.team, req.model, req, alias.cache.threshold, alias.cache.ttl_s)
                hit, hit_header = (found[0], f"hit;similarity={found[1]:.3f}") if found else (None, "")
            else:
                hit, hit_header = exact_cache.get(key.team, req.model, req, alias.cache.ttl_s), "hit"
            if hit is not None:
                if limiter:
                    limiter.settle(res, 0)  # no model was called: give back the token estimate
                ledger.record(key, req.model, "cache", hit.usage, 0.0, cached=True)
                rec.cache, rec.deployment, rec.cost_usd = hit_header, "cache", 0.0
                rec.prompt_tokens, rec.completion_tokens, rec.output_text = hit.usage.prompt_tokens, hit.usage.completion_tokens, hit.content
                body = to_openai(hit, alias=req.model, response_id=response_id, created=created)
                headers = {**trace_headers("cache", 0), **limit_headers, "x-gatey-cost-usd": f"{0:.6f}", "x-gatey-cache": hit_header, **guard_headers()}
                return JSONResponse(body, headers=headers)
        if req.stream:
            # settles the reservation if no stream opens; once it does, sse_events' on_done settles it
            chunks, dep, attempts = await settled(limiter, res, dispatcher.open_stream(req), on_success=False)
            rec.deployment, rec.attempts = dep.key, attempts

            def done(usage: Usage | None, text: str) -> None:
                estimated = usage is None
                if estimated:  # cut, or the client left: estimate what was used rather than record nothing
                    usage = Usage(prompt_tokens=input_tokens(req), completion_tokens=estimate_sent(req, text) - input_tokens(req))
                if limiter:
                    limiter.settle(res, usage.total_tokens)
                if ledger is not None:
                    ledger.record(key, req.model, dep.key, usage, cost_usd(dep, usage), estimated=estimated)
                rec.prompt_tokens, rec.completion_tokens, rec.cost_usd = usage.prompt_tokens, usage.completion_tokens, cost_usd(dep, usage)
                rec.output_text = text
                if estimated:
                    rec.error_code = rec.error_code or "stream_incomplete"

            if guard is not None and guard.moderate_output:
                # Nothing may reach the client before the verdict, so read the whole answer first.
                collected = []
                try:
                    async for chunk in chunks:
                        collected.append(chunk)
                except BaseException:
                    done(None, "".join(c.delta for c in collected))
                    raise
                finally:
                    await chunks.aclose()
                full_usage = next((c.usage for c in reversed(collected) if c.usage), None)
                try:
                    await moderate("".join(c.delta for c in collected))
                except GatewayHTTPError:
                    done(full_usage, "".join(c.delta for c in collected))  # the call was made: record and settle it
                    raise
                notes.insert(0, "buffered")

                async def replay():
                    for chunk in collected:
                        yield chunk

                chunks = replay()
            include_usage = bool((req.stream_options or {}).get("include_usage"))
            events = sse_events(
                chunks, alias=req.model, response_id=response_id, created=created, include_usage=include_usage, on_done=done
            )
            headers = {**trace_headers(dep.key, attempts), **limit_headers, **cache_headers, **guard_headers()}
            return StreamingResponse(events, media_type="text/event-stream", headers=headers)
        resp, dep, attempts = await settled(limiter, res, dispatcher.complete(req))
        cost = cost_usd(dep, resp.usage)
        rec.deployment, rec.attempts, rec.cost_usd, rec.output_text = dep.key, attempts, cost, resp.content
        rec.prompt_tokens, rec.completion_tokens = resp.usage.prompt_tokens, resp.usage.completion_tokens
        if ledger is not None:
            ledger.record(key, req.model, dep.key, resp.usage, cost)
        if guard is not None and guard.moderate_output:
            await moderate(resp.content)  # a blocked answer was paid for (recorded above) but is never cached
        if cacheable:
            (semantic_cache if alias.cache.mode == "semantic" else exact_cache).put(key.team, req.model, req, resp)
        body = to_openai(resp, alias=req.model, response_id=response_id, created=created)
        headers = {**trace_headers(dep.key, attempts), **limit_headers, "x-gatey-cost-usd": f"{cost:.6f}", **cache_headers, **guard_headers()}
        return JSONResponse(body, headers=headers)

    return app
