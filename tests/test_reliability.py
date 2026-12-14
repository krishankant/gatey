import random

from gatey.reliability import CircuitBreaker, backoff_delay


def test_backoff_full_jitter_bounds():
    rng = random.Random(0)
    for _ in range(500):
        assert 0 <= backoff_delay(3, 0.5, 8, rng) <= 4
        assert 0 <= backoff_delay(10, 0.5, 8, rng) <= 8
    spread = [backoff_delay(3, 0.5, 8, rng) for _ in range(2000)]
    assert 1.8 <= sum(spread) / len(spread) <= 2.2  # uniform on [0, 4] averages 2


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_breaker_opens_half_opens_closes():
    clock = Clock()
    b = CircuitBreaker(threshold=3, cooldown_s=30, clock=clock)
    for _ in range(2):
        b.record_failure()
    assert b.state == "closed" and b.allow()
    b.record_failure()
    assert b.state == "open" and not b.allow()
    clock.t = 29.9
    assert not b.allow()
    clock.t = 30.0
    assert b.allow()  # one trial call
    assert b.state == "half_open"
    assert not b.allow()  # only one at a time
    b.record_success()
    assert b.state == "closed" and b.allow()


def test_breaker_success_resets_count():
    b = CircuitBreaker(threshold=3, cooldown_s=30, clock=Clock())
    b.record_failure(); b.record_failure(); b.record_success(); b.record_failure(); b.record_failure()
    assert b.state == "closed"


def test_breaker_half_open_failure_reopens():
    clock = Clock()
    b = CircuitBreaker(threshold=1, cooldown_s=10, clock=clock)
    b.record_failure()
    clock.t = 10
    assert b.allow()
    b.record_failure()
    assert b.state == "open"
    clock.t = 15
    assert not b.allow()
    clock.t = 20
    assert b.allow()


def test_release_frees_half_open_trial():
    clock = Clock()
    b = CircuitBreaker(threshold=1, cooldown_s=10, clock=clock)
    b.record_failure()
    clock.t = 10
    assert b.allow() and not b.allow()
    b.release()
    assert b.state == "open"
    assert b.allow()  # a new trial is allowed
