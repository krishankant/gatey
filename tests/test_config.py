import pytest

from gatey.config import build_providers, load_config
from gatey.errors import ConfigError

BASE = """
providers:
  fake: {type: fake}
  anthropic: {type: anthropic, api_key_env: ANTHROPIC_API_KEY}
models:
"""


def write(tmp_path, models: str):
    p = tmp_path / "g.yaml"
    p.write_text(BASE + models)
    return p


def test_unknown_provider_names_alias(tmp_path):
    p = write(tmp_path, "  my-alias:\n    deployments: [{provider: nope, model: echo}]\n")
    with pytest.raises(ConfigError, match="my-alias"):
        load_config(p)


def test_empty_deployments(tmp_path):
    p = write(tmp_path, "  empty-alias:\n    deployments: []\n")
    with pytest.raises(ConfigError, match="empty-alias"):
        load_config(p)


def test_all_weights_zero(tmp_path):
    p = write(tmp_path, "  zero-alias:\n    deployments: [{provider: fake, model: echo, weight: 0}]\n")
    with pytest.raises(ConfigError, match="zero-alias"):
        load_config(p)


def test_unknown_fallback(tmp_path):
    p = write(tmp_path, "  a:\n    deployments: [{provider: fake, model: echo}]\n    fallbacks: [ghost]\n")
    with pytest.raises(ConfigError, match="'a'"):
        load_config(p)


def test_fallback_cycle(tmp_path):
    p = write(
        tmp_path,
        "  a:\n    deployments: [{provider: fake, model: echo}]\n    fallbacks: [b]\n"
        "  b:\n    deployments: [{provider: fake, model: echo}]\n    fallbacks: [a]\n",
    )
    with pytest.raises(ConfigError, match="cycle"):
        load_config(p)


def test_missing_key_provider_left_out(tmp_path):
    cfg = load_config(write(tmp_path, "  a:\n    deployments: [{provider: anthropic, model: claude}]\n"))
    providers = build_providers(cfg, env={})
    assert "anthropic" not in providers
    assert "fake" in providers


def test_repo_config_loads():
    cfg = load_config("ops/gatey.yaml")
    assert "gatey-echo" in cfg.models


def test_anthropic_without_key_env_uses_default_name(tmp_path):
    p = tmp_path / "g.yaml"
    p.write_text("providers:\n  claude: {type: anthropic}\nmodels:\n  a:\n    deployments: [{provider: claude, model: m}]\n")
    cfg = load_config(p)
    assert cfg.providers["claude"].key_env == "ANTHROPIC_API_KEY"
    assert "claude" not in build_providers(cfg, env={})
    assert "claude" in build_providers(cfg, env={"ANTHROPIC_API_KEY": "k"})
