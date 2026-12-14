"""Two building blocks for surviving a flaky provider: backoff with jitter, and a circuit breaker."""

from __future__ import annotations

import random
import time
from typing import Callable, Literal


def backoff_delay(attempt: int, base: float, cap: float, rng: random.Random) -> float:
    """"Full jitter": a random wait between 0 and an exponentially growing ceiling.

    attempt 0 -> up to base, 1 -> up to 2*base, 2 -> up to 4*base ... never above cap.
    The randomness spreads out clients that failed at the same moment, so they
    don't all retry at the same moment too.
    """
    return rng.uniform(0, min(cap, base * 2**attempt))


class CircuitBreaker:
    """Stop calling a deployment that keeps failing; try it again, once, after a cool-down.

    closed    -> calls go through; `threshold` failures in a row open it
    open      -> calls are refused until `cooldown_s` has passed
    half_open -> one trial call goes through: success closes it, failure re-opens it
    """

    def __init__(self, threshold: int, cooldown_s: float, clock: Callable[[], float] = time.monotonic):
        self.threshold = threshold
        self.cooldown_s = cooldown_s
        self.clock = clock
        self.failures = 0
        self.opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def state(self) -> Literal["closed", "open", "half_open"]:
        if self.opened_at is None:
            return "closed"
        if self._trial_in_flight:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        if self._trial_in_flight or self.clock() - self.opened_at < self.cooldown_s:
            return False
        self._trial_in_flight = True
        return True

    def release(self) -> None:
        """A call ended without a verdict on the deployment's health (a 4xx, or the caller gave up).

        If it was the half-open trial, free the trial slot so the next caller can make one.
        """
        self._trial_in_flight = False

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None
        self._trial_in_flight = False

    def record_failure(self) -> None:
        self.failures += 1
        if self._trial_in_flight or self.failures >= self.threshold:
            self.opened_at = self.clock()
            self._trial_in_flight = False
