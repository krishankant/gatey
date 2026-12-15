"""The Dispatcher: one request, many chances.

For the requested alias and then each of its fallback aliases, it tries the
deployments in the router's order. Each deployment gets retries with backoff
for failures worth retrying, behind its own circuit breaker.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable, Literal, TypeVar

from gatey.config import Config, Deployment
from gatey.errors import ProviderError, ProviderTimeout, ProviderUnavailable
from gatey.providers.base import Provider
from gatey.reliability import CircuitBreaker, backoff_delay
from gatey.router import Router
from gatey.streaming import primed
from gatey.types import ChatRequest, ChatResponse, StreamChunk

T = TypeVar("T")
log = logging.getLogger("gatey.dispatch")


@dataclass(frozen=True)
class Attempt:
    """One provider attempt, reported to observability: what was tried, how it went, what comes next."""

    alias: str
    deployment: str
    number: int  # 1, 2, 3 ... across the whole request
    started: float  # wall clock, seconds
    ended: float
    outcome: Literal["ok", "error", "timeout", "skipped_open_circuit"]
    status: int | None  # the provider's error status, if any
    retry_delay: float | None  # the backoff this failure scheduled before the next try, if any


class Dispatcher:
    def __init__(
        self,
        config: Config,
        providers: dict[str, Provider],
        router: Router,
        rng: random.Random | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        on_attempt: Callable[[Attempt], None] | None = None,
    ):
        self.config = config
        self.providers = providers
        self.router = router
        self.rng = rng or random.Random()
        self.sleep = sleep
        self.clock = clock
        self.breakers: dict[str, CircuitBreaker] = {}
        self.on_attempt = on_attempt

    def breaker(self, dep: Deployment) -> CircuitBreaker:
        r = self.config.reliability
        if dep.key not in self.breakers:
            self.breakers[dep.key] = CircuitBreaker(r.breaker_threshold, r.breaker_cooldown_s, self.clock)
        return self.breakers[dep.key]

    def chain(self, alias: str) -> list[str]:
        """The alias, then its fallbacks (and theirs), in order, each once."""
        out: list[str] = []

        def visit(a: str) -> None:
            if a not in out:
                out.append(a)
                for fb in self.config.models[a].fallbacks:
                    visit(fb)

        visit(alias)
        return out

    async def _run(self, alias: str, call: Callable[[Provider, Deployment], Awaitable[T]]) -> tuple[T, Deployment, int]:
        r = self.config.reliability
        attempts = 0
        last: ProviderError | None = None
        for a in self.chain(alias):
            if a != alias:
                log.info("fallback: %s -> %s", alias, a)
            for dep in self.router.ordered(a):
                provider = self.providers.get(dep.provider)
                if provider is None:
                    env = self.config.providers[dep.provider].key_env
                    last = ProviderUnavailable(f"provider '{dep.provider}' is not configured: set {env}", retryable=False)
                    continue
                breaker = self.breaker(dep)
                for attempt in range(1 + r.max_retries):
                    if not breaker.allow():
                        now = time.time()
                        self._report(a, dep, attempts, now, now, "skipped_open_circuit", None, None)
                        break
                    attempts += 1
                    started, wall_started = self.clock(), time.time()
                    try:
                        result = await asyncio.wait_for(call(provider, dep), r.timeout_s)
                    except asyncio.CancelledError:
                        breaker.release()  # the client went away mid-call: no verdict on the deployment
                        raise
                    except asyncio.TimeoutError:
                        err: ProviderError = ProviderTimeout()
                    except ProviderError as e:
                        err = e
                    else:
                        breaker.record_success()
                        self.router.record_latency(dep, self.clock() - started)
                        self._report(a, dep, attempts, wall_started, time.time(), "ok", None, None)
                        return result, dep, attempts
                    last = err
                    outcome = "timeout" if isinstance(err, ProviderTimeout) else "error"
                    if not err.retryable:
                        breaker.release()
                        self._report(a, dep, attempts, wall_started, time.time(), outcome, err.status, None)
                        break  # the request's fault, not the deployment's: no retry, no breaker strike
                    was_open = breaker.state == "open"
                    breaker.record_failure()
                    if breaker.state == "open" and not was_open:
                        log.warning("circuit open: %s (after %d failures; cool-down %ss)", dep.key, breaker.failures, r.breaker_cooldown_s)
                    if breaker.state == "open" or attempt == r.max_retries or (err.retry_after or 0) > r.backoff_cap_s:
                        # the circuit just opened, or we're out of retries, or told to wait longer than we're willing to
                        self._report(a, dep, attempts, wall_started, time.time(), outcome, err.status, None)
                        break
                    delay = max(backoff_delay(attempt, r.backoff_base_s, r.backoff_cap_s, self.rng), err.retry_after or 0)
                    self._report(a, dep, attempts, wall_started, time.time(), outcome, err.status, delay)
                    log.info("retry %s in %.2fs after %s: %s", dep.key, delay, err.status, err.message)
                    await self.sleep(delay)
        if attempts == 0 and not isinstance(last, ProviderUnavailable):
            raise ProviderUnavailable(f"all deployments for {alias} are unavailable (circuit open)")
        assert last is not None
        raise last

    def _report(self, alias, dep, number, started, ended, outcome, status, delay) -> None:
        if self.on_attempt is not None:
            self.on_attempt(Attempt(alias, dep.key, number, started, ended, outcome, status, delay))

    async def complete(self, req: ChatRequest) -> tuple[ChatResponse, Deployment, int]:
        return await self._run(req.model, lambda p, d: p.complete(req, d.model))

    async def open_stream(self, req: ChatRequest) -> tuple[AsyncIterator[StreamChunk], Deployment, int]:
        """Retries and fallbacks cover only getting the first chunk. After that, a failure is the client's to see."""
        return await self._run(req.model, lambda p, d: primed(p.stream(req, d.model)))
