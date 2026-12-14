import random

import pytest

from gatey.config import Config
from gatey.router import Router


def cfg(strategy, deps):
    return Config.model_validate(
        {
            "providers": {"p": {"type": "fake"}},
            "models": {"m": {"strategy": strategy, "deployments": [{"provider": "p", **d} for d in deps]}},
        }
    )


def test_weighted_ratio():
    r = Router(cfg("weighted", [{"model": "A", "weight": 3}, {"model": "B", "weight": 1}]), rng=random.Random(7))
    firsts = [r.ordered("m")[0].model for _ in range(4000)]
    share = firsts.count("A") / len(firsts)
    assert 0.72 <= share <= 0.78


def test_weighted_rest_in_descending_weight():
    deps = [{"model": "A", "weight": 1}, {"model": "B", "weight": 5}, {"model": "C", "weight": 2}]
    r = Router(cfg("weighted", deps), rng=random.Random(1))
    for _ in range(50):
        order = [d.model for d in r.ordered("m")]
        rest = [m for m in ["B", "C", "A"] if m != order[0]]
        assert order[1:] == rest
        assert sorted(order) == ["A", "B", "C"]


def test_weighted_zero_weight_never_first():
    r = Router(cfg("weighted", [{"model": "A", "weight": 0}, {"model": "B", "weight": 1}]), rng=random.Random(3))
    assert all(r.ordered("m")[0].model == "B" for _ in range(500))
    assert [d.model for d in r.ordered("m")] == ["B", "A"]


def test_cheapest_order():
    deps = [
        {"model": "pricey", "price_in": 3, "price_out": 15},
        {"model": "cheap", "price_in": 0.1, "price_out": 0.5},
        {"model": "mid", "price_in": 1, "price_out": 5},
        {"model": "mid2", "price_in": 1, "price_out": 5},
    ]
    assert [d.model for d in Router(cfg("cheapest", deps)).ordered("m")] == ["cheap", "mid", "mid2", "pricey"]


def test_fastest_prefers_unseen_then_lowest_ewma():
    r = Router(cfg("fastest", [{"model": "A"}, {"model": "B"}, {"model": "C"}]))
    a, b, c = r.config.models["m"].deployments
    r.record_latency(a, 2.0)
    r.record_latency(b, 0.5)
    assert [d.model for d in r.ordered("m")] == ["C", "B", "A"]


def test_ewma_math():
    r = Router(cfg("fastest", [{"model": "A"}]))
    a = r.config.models["m"].deployments[0]
    assert r.latency(a) is None
    r.record_latency(a, 1.0)
    assert r.latency(a) == 1.0
    r.record_latency(a, 2.0)
    assert r.latency(a) == pytest.approx(1.0 * 0.7 + 2.0 * 0.3)


def test_unknown_alias_keyerror():
    with pytest.raises(KeyError):
        Router(cfg("weighted", [{"model": "A"}])).ordered("nope")
