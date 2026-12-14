"""Routing: which deployment behind an alias to try first, and in what order to try the rest."""

from __future__ import annotations

import random

from gatey.config import Config, Deployment

ALPHA = 0.3  # how much the newest latency counts in the moving average


class Router:
    def __init__(self, config: Config, rng: random.Random | None = None):
        self.config = config
        self.rng = rng or random.Random()
        self._latency: dict[str, float] = {}

    def ordered(self, alias: str) -> list[Deployment]:
        m = self.config.models[alias]  # KeyError for an unknown alias
        deps = list(m.deployments)
        if m.strategy == "cheapest":
            return sorted(deps, key=lambda d: d.price_in + d.price_out)  # stable: ties keep config order
        if m.strategy == "fastest":
            # never-seen deployments first (-1), so each gets measured; then lowest average latency
            return sorted(deps, key=lambda d: self._latency.get(d.key, -1.0))
        live = [d for d in deps if d.weight > 0]
        first = self.rng.choices(live, weights=[d.weight for d in live])[0]
        rest = sorted((d for d in deps if d is not first), key=lambda d: -d.weight)
        return [first, *rest]

    def record_latency(self, dep: Deployment, seconds: float) -> None:
        old = self._latency.get(dep.key)
        self._latency[dep.key] = seconds if old is None else (1 - ALPHA) * old + ALPHA * seconds

    def latency(self, dep: Deployment) -> float | None:
        return self._latency.get(dep.key)
