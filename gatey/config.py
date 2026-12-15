"""The gateway's one config file: providers, model aliases and reliability settings.

A broken config fails here, at startup, with the alias named, never at the
first request.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Mapping

import yaml
from pydantic import BaseModel, Field, ValidationError

from gatey.errors import ConfigError
from gatey.providers.base import Provider


class ProviderConfig(BaseModel):
    type: Literal["fake", "ollama", "anthropic"]
    base_url: str | None = None
    api_key_env: str | None = None

    @property
    def key_env(self) -> str | None:
        """The environment variable holding this provider's key, if it needs one."""
        return self.api_key_env or ("ANTHROPIC_API_KEY" if self.type == "anthropic" else None)


class Deployment(BaseModel):
    provider: str
    model: str
    weight: float = 1.0
    price_in: float = 0.0  # USD per 1M input tokens
    price_out: float = 0.0  # USD per 1M output tokens

    @property
    def key(self) -> str:
        return f"{self.provider}/{self.model}"


class CacheConfig(BaseModel):
    mode: Literal["exact", "semantic"] = "exact"
    ttl_s: float = 3600
    threshold: float = 0.95  # semantic mode only: the lowest cosine similarity that counts as a hit


class Guardrails(BaseModel):
    redact_pii: bool = False  # payment card numbers (Luhn-checked) and email addresses
    injection: Literal["off", "flag", "block"] = "off"
    injection_threshold: float = 0.5
    moderate_output: bool = False
    moderation_model: str = "ollama/llama-guard3:1b"
    fail_open: bool = False  # if moderation is unavailable: False = refuse (503), True = send unchecked, with a warning


class ModelAlias(BaseModel):
    strategy: Literal["weighted", "cheapest", "fastest"] = "weighted"
    deployments: list[Deployment]
    fallbacks: list[str] = []
    cache: CacheConfig | None = None
    guardrails: Guardrails | None = None


class Reliability(BaseModel):
    timeout_s: float = 30
    max_retries: int = 2
    backoff_base_s: float = 0.5
    backoff_cap_s: float = 8
    breaker_threshold: int = 3
    breaker_cooldown_s: float = 30


class Auth(BaseModel):
    required: bool = False


class Observability(BaseModel):
    enabled: bool = False
    log_path: str | None = None  # one JSON line per request; None = stderr
    trace_path: str | None = None  # spans as JSON lines; None = no spans
    capture_content: bool = False  # put message text in spans (opt-in, as in the GenAI conventions)


class Budgets(BaseModel):
    enabled: bool = False
    teams: dict[str, float] = {}  # USD per UTC day


class Limits(BaseModel):
    enabled: bool = False
    default_rpm: int | None = Field(default=None, gt=0)  # None = no limit; 0 is refused, not "unlimited"
    default_tpm: int | None = Field(default=None, gt=0)
    max_body_bytes: int | None = Field(default=None, gt=0)  # larger request bodies get 413; None = no cap


class Config(BaseModel):
    providers: dict[str, ProviderConfig]
    models: dict[str, ModelAlias]
    reliability: Reliability = Reliability()
    state_path: str = "var/gatey.db"
    auth: Auth = Auth()
    limits: Limits = Limits()
    budgets: Budgets = Budgets()
    observability: Observability = Observability()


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
    from gatey.providers.anthropic import AnthropicProvider
    from gatey.providers.fake import FakeProvider
    from gatey.providers.ollama import OllamaProvider

    out: dict[str, Provider] = {}
    for name, pc in config.providers.items():
        if pc.key_env and not env.get(pc.key_env):
            continue
        if pc.type == "fake":
            out[name] = FakeProvider(name=name)
        elif pc.type == "ollama":
            out[name] = OllamaProvider(base_url=pc.base_url or "http://localhost:11434", name=name)
        elif pc.type == "anthropic":
            out[name] = AnthropicProvider(api_key=env[pc.key_env], base_url=pc.base_url or "https://api.anthropic.com", name=name)
    return out
