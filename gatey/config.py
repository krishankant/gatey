"""The gateway's one config file: providers, model aliases and reliability settings.

A broken config fails here, at startup, with the alias named, never at the
first request.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Mapping

import yaml
from pydantic import BaseModel, ValidationError

from gatey.errors import ConfigError
from gatey.providers.base import Provider


class ProviderConfig(BaseModel):
    type: Literal["fake", "ollama", "anthropic"]
    base_url: str | None = None
    api_key_env: str | None = None


class Deployment(BaseModel):
    provider: str
    model: str
    weight: float = 1.0
    price_in: float = 0.0  # USD per 1M input tokens
    price_out: float = 0.0  # USD per 1M output tokens

    @property
    def key(self) -> str:
        return f"{self.provider}/{self.model}"


class ModelAlias(BaseModel):
    strategy: Literal["weighted", "cheapest", "fastest"] = "weighted"
    deployments: list[Deployment]
    fallbacks: list[str] = []


class Reliability(BaseModel):
    timeout_s: float = 30
    max_retries: int = 2
    backoff_base_s: float = 0.5
    backoff_cap_s: float = 8
    breaker_threshold: int = 3
    breaker_cooldown_s: float = 30


class Config(BaseModel):
    providers: dict[str, ProviderConfig]
    models: dict[str, ModelAlias]
    reliability: Reliability = Reliability()


def validate(cfg: Config) -> Config:
    for alias, m in cfg.models.items():
        if not m.deployments:
            raise ConfigError(f"model alias '{alias}' has no deployments")
        for d in m.deployments:
            if d.provider not in cfg.providers:
                raise ConfigError(f"model alias '{alias}' uses unknown provider '{d.provider}'")
        if all(d.weight <= 0 for d in m.deployments):
            raise ConfigError(f"model alias '{alias}': every deployment has weight 0, so none can be chosen")
        for fb in m.fallbacks:
            if fb not in cfg.models:
                raise ConfigError(f"model alias '{alias}' falls back to unknown alias '{fb}'")
    for start in cfg.models:  # follow fallbacks depth-first; meeting an alias already on the path is a cycle
        stack = [(start, (start,))]
        while stack:
            alias, path = stack.pop()
            for fb in cfg.models[alias].fallbacks:
                if fb in path:
                    raise ConfigError(f"fallback cycle: {' -> '.join(path + (fb,))}")
                stack.append((fb, path + (fb,)))
    return cfg


def load_config(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    try:
        cfg = Config.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(f"{path}: {e}") from e
    return validate(cfg)


def build_providers(config: Config, env: Mapping[str, str] = os.environ) -> dict[str, Provider]:
    """One adapter per configured provider. A provider whose API key is not set is left out."""
    from gatey.providers.fake import FakeProvider

    out: dict[str, Provider] = {}
    for name, pc in config.providers.items():
        if pc.api_key_env and not env.get(pc.api_key_env):
            continue
        if pc.type == "fake":
            out[name] = FakeProvider(name=name)
    return out
