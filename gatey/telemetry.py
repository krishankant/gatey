"""Observability: one log line, one trace and a set of metrics per request.

What it records: ids, names, counts, timings and outcomes. Never secrets, and never message
text unless `observability.capture_content` is switched on (the OpenTelemetry GenAI
conventions make content opt-in too).
"""

from __future__ import annotations

import contextvars
import json
import re
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Sequence

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import SpanKind, Status, StatusCode
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from gatey.config import Config
from gatey.dispatch import Attempt

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_NS = 1_000_000_000


@dataclass
class RequestRecord:
    """Filled in by the pipeline as the request goes along; written out once when it ends."""

    request_id: str
    key_id: str | None = None
    team: str | None = None
    alias: str | None = None
    deployment: str | None = None
    attempts: int = 0
    status: int | None = None
    error_code: str | None = None
    stream: bool = False
    cache: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None
    guardrail: str | None = None
    latency_s: float | None = None
    # not written to the log line:
    attempt_list: list[Attempt] = field(default_factory=list, repr=False)
    input_messages: list[dict] | None = field(default=None, repr=False)
    output_text: str | None = field(default=None, repr=False)

    def log_fields(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("attempt_list", "input_messages", "output_text"):
            d.pop(k)
        return d


_current: contextvars.ContextVar[RequestRecord | None] = contextvars.ContextVar("gatey_request", default=None)


def current() -> RequestRecord:
    """The record of the request being handled (a throwaway one when observability is off)."""
    rec = _current.get()
    return rec if rec is not None else RequestRecord(request_id="")


class JsonLinesSpanExporter(SpanExporter):
    """Writes each finished span as one JSON line. Good enough to read by eye or with jq; no collector needed."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        with self._lock, open(self.path, "a") as f:
            for s in spans:
                f.write(json.dumps(json.loads(s.to_json())) + "\n")
        return SpanExportResult.SUCCESS


def _provider_name(config: Config, deployment: str) -> str:
    """gen_ai.provider.name: the convention's well-known value where there is one, e.g. 'ollama'."""
    provider = deployment.split("/", 1)[0]
    kind = config.providers[provider].type if provider in config.providers else provider
    return "gatey.fake" if kind == "fake" else kind


class Telemetry:
    def __init__(self, config: Config, breakers: dict | None = None):
        self.config = config
        self.obs = config.observability
        self.breakers = breakers if breakers is not None else {}
        self.registry = CollectorRegistry()
        r = self.registry
        self.requests = Counter("gatey_requests", "Requests by alias and HTTP status", ["alias", "status"], registry=r)
        self.seconds = Histogram("gatey_request_seconds", "Request latency", ["alias"], registry=r)
        self.tokens = Counter("gatey_tokens", "Tokens by alias and kind (input, output)", ["alias", "kind"], registry=r)
        self.cost = Counter("gatey_cost_usd", "Spend in USD by team", ["team"], registry=r)
        self.cache = Counter("gatey_cache", "Cache results by alias", ["alias", "result"], registry=r)
        self.attempts = Counter("gatey_provider_attempts", "Provider attempts", ["deployment", "outcome"], registry=r)
        self.circuit = Gauge("gatey_circuit_open", "1 while a deployment's circuit is open", ["deployment"], registry=r)
        self.tracer = None
        if self.obs.trace_path:
            tp = TracerProvider(resource=Resource.create({"service.name": "gatey"}))
            tp.add_span_processor(SimpleSpanProcessor(JsonLinesSpanExporter(self.obs.trace_path)))
            self.tracer = tp.get_tracer("gatey")

    # --- called by the dispatcher and the middleware ---

    def on_attempt(self, a: Attempt) -> None:
        current().attempt_list.append(a)
        self.attempts.labels(a.deployment, a.outcome).inc()

    def metrics_text(self) -> bytes:
        for key, breaker in self.breakers.items():
            self.circuit.labels(key).set(1 if breaker.state == "open" else 0)
        return generate_latest(self.registry)

    def start(self, header_id: str | None) -> tuple[RequestRecord, contextvars.Token, float]:
        rid = header_id if header_id and _REQUEST_ID.match(header_id) else uuid.uuid4().hex
        rec = RequestRecord(request_id=rid)
        return rec, _current.set(rec), time.time()

    def finish(self, rec: RequestRecord, started: float) -> None:
        ended = time.time()
        rec.latency_s = round(ended - started, 6)
        if rec.cost_usd is not None:
            rec.cost_usd = round(rec.cost_usd, 8)  # 1.99e-05, not 1.9900000000000003e-05
        if rec.attempts == 0:  # the call failed, so the pipeline never learned the count: take it from the attempts
            rec.attempts = sum(a.outcome != "skipped_open_circuit" for a in rec.attempt_list)
        self._log(rec)
        self._metrics(rec)
        if self.tracer is not None:
            self._spans(rec, started, ended)

    # --- the three sinks ---

    def _log(self, rec: RequestRecord) -> None:
        line = json.dumps({"ts": round(time.time(), 3), **rec.log_fields()}, separators=(",", ":"))
        if self.obs.log_path:
            with open(self.obs.log_path, "a") as f:
                f.write(line + "\n")
        else:
            print(line, file=sys.stderr)

    def _metrics(self, rec: RequestRecord) -> None:
        alias = rec.alias or "-"
        self.requests.labels(alias, str(rec.status)).inc()
        self.seconds.labels(alias).observe(rec.latency_s or 0)
        if rec.prompt_tokens:
            self.tokens.labels(alias, "input").inc(rec.prompt_tokens)
        if rec.completion_tokens:
            self.tokens.labels(alias, "output").inc(rec.completion_tokens)
        if rec.cost_usd and rec.team:
            self.cost.labels(rec.team).inc(rec.cost_usd)
        if rec.cache:
            self.cache.labels(alias, rec.cache.split(";")[0]).inc()

    def _spans(self, rec: RequestRecord, started: float, ended: float) -> None:
        attrs: dict[str, Any] = {
            "gen_ai.operation.name": "chat",
            "gatey.request_id": rec.request_id,
            "http.response.status_code": rec.status or 0,
            "gatey.attempts": rec.attempts,
        }
        if rec.alias:
            attrs["gen_ai.request.model"] = rec.alias
        for k, v in (
            ("gatey.key_id", rec.key_id), ("gatey.team", rec.team), ("gatey.deployment", rec.deployment),
            ("gatey.cache", rec.cache), ("gatey.cost_usd", rec.cost_usd), ("gatey.guardrail", rec.guardrail),
            ("gen_ai.usage.input_tokens", rec.prompt_tokens), ("gen_ai.usage.output_tokens", rec.completion_tokens),
            ("error.type", rec.error_code), ("gen_ai.request.stream", rec.stream or None),
        ):
            if v is not None:
                attrs[k] = v
        if self.obs.capture_content:
            if rec.input_messages is not None:
                attrs["gen_ai.input.messages"] = json.dumps(
                    [{"role": m["role"], "parts": [{"type": "text", "content": m["content"]}]} for m in rec.input_messages]
                )
            if rec.output_text is not None:
                attrs["gen_ai.output.messages"] = json.dumps(
                    [{"role": "assistant", "parts": [{"type": "text", "content": rec.output_text}]}]
                )
        span = self.tracer.start_span(
            f"chat {rec.alias or '-'}", kind=SpanKind.SERVER, start_time=int(started * _NS), attributes=attrs
        )
        if rec.status and rec.status >= 500:
            span.set_status(Status(StatusCode.ERROR))
        parent = trace.set_span_in_context(span)
        for a in rec.attempt_list:
            model = a.deployment.split("/", 1)[1]
            a_attrs: dict[str, Any] = {
                "gen_ai.operation.name": "chat",
                "gen_ai.provider.name": _provider_name(self.config, a.deployment),
                "gen_ai.request.model": model,
                "gatey.alias": a.alias,
                "gatey.attempt": a.number,
                "gatey.outcome": a.outcome,
            }
            if a.status is not None:
                a_attrs["error.type"] = str(a.status)
            elif a.outcome == "timeout":
                a_attrs["error.type"] = "timeout"
            if a.retry_delay is not None:
                a_attrs["gatey.retry_delay_s"] = round(a.retry_delay, 4)
            if a.outcome == "ok":
                a_attrs["gen_ai.response.model"] = model
                if rec.prompt_tokens is not None:
                    a_attrs["gen_ai.usage.input_tokens"] = rec.prompt_tokens
                if rec.completion_tokens is not None:
                    a_attrs["gen_ai.usage.output_tokens"] = rec.completion_tokens
            child = self.tracer.start_span(
                f"chat {model}", context=parent, kind=SpanKind.CLIENT, start_time=int(a.started * _NS), attributes=a_attrs
            )
            if a.outcome not in ("ok",):
                child.set_status(Status(StatusCode.ERROR))
            child.end(end_time=int(a.ended * _NS))
        span.end(end_time=int(ended * _NS))


class TelemetryMiddleware:
    """Pure ASGI middleware around /v1: so 401s and 422s are logged too, and a stream is logged when it really ends."""

    def __init__(self, app, telemetry: Telemetry):
        self.app = app
        self.telemetry = telemetry

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/v1/"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        rec, token, started = self.telemetry.start(headers.get(b"x-request-id", b"").decode("latin-1") or None)
        finished = False

        def finish() -> None:
            nonlocal finished
            if not finished:
                finished = True
                self.telemetry.finish(rec, started)

        async def wrapped_send(message):
            if message["type"] == "http.response.start":
                rec.status = message["status"]
                message = {**message, "headers": [*message.get("headers", []), (b"x-request-id", rec.request_id.encode())]}
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                finish()

        try:
            await self.app(scope, receive, wrapped_send)
        except BaseException:
            if rec.status is None:
                rec.error_code = rec.error_code or "client_disconnected"
            raise
        finally:
            if not finished and rec.status is not None and rec.error_code is None:
                rec.error_code = "client_disconnected"
            finish()
            _current.reset(token)
