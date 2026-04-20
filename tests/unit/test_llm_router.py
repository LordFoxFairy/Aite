"""测试 ``.aite/config.json`` 路由解析。"""
import json

import pytest

from aite.core.errors import AiteError
from aite.interfaces.llm_router import find_config, resolve

# ------------------------------------------------------------------ fixtures


_SAMPLE_CONFIG = {
    "providers": [
        {
            "name": "openrouter",
            "protocol": "openai",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key_env": "OPENROUTER_API_KEY",
            "models": ["anthropic/claude-sonnet-4"],
        },
        {
            "name": "bigmodel",
            "protocol": "openai",
            "base_url": "https://open.bigmodel.cn/api/coding/paas/v4",
            "api_key": "literal-key-abcdef12345678",
            "models": ["glm-5"],
        },
    ],
    "router": {
        "sonnet": "openrouter:anthropic/claude-sonnet-4",
        "default": "bigmodel:glm-5",
    },
}


@pytest.fixture
def config_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(_SAMPLE_CONFIG), encoding="utf-8")
    return p


# ------------------------------------------------------------------ resolve


def test_resolve_default_uses_literal_key(config_file):
    r = resolve(config_file, alias=None)
    assert r.protocol == "openai"
    assert r.provider_name == "bigmodel"
    assert r.model == "glm-5"
    assert r.base_url == "https://open.bigmodel.cn/api/coding/paas/v4"
    assert r.api_key == "literal-key-abcdef12345678"


def test_resolve_alias_reads_env_var(config_file, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "env-key-xyz")
    r = resolve(config_file, alias="sonnet")
    assert r.provider_name == "openrouter"
    assert r.model == "anthropic/claude-sonnet-4"
    assert r.api_key == "env-key-xyz"


def test_resolve_missing_env_var_raises(config_file, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(AiteError) as ex:
        resolve(config_file, alias="sonnet")
    assert ex.value.code == "CONFIG_ENV_MISSING"


def test_resolve_unknown_alias_raises(config_file):
    with pytest.raises(AiteError) as ex:
        resolve(config_file, alias="does_not_exist")
    assert ex.value.code == "CONFIG_ROUTE_MISSING"


def test_resolve_malformed_target_raises(tmp_path):
    cfg = {"providers": [], "router": {"default": "no-colon"}}
    p = tmp_path / "c.json"
    p.write_text(json.dumps(cfg))
    with pytest.raises(AiteError) as ex:
        resolve(p)
    assert ex.value.code == "CONFIG_ROUTE_MALFORMED"


def test_resolve_provider_not_listed_raises(tmp_path):
    cfg = {"providers": [], "router": {"default": "ghost:gpt-x"}}
    p = tmp_path / "c.json"
    p.write_text(json.dumps(cfg))
    with pytest.raises(AiteError) as ex:
        resolve(p)
    assert ex.value.code == "CONFIG_PROVIDER_MISSING"


def test_resolve_bad_json_raises(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("{not valid json")
    with pytest.raises(AiteError) as ex:
        resolve(p)
    assert ex.value.code == "CONFIG_CORRUPT"


def test_resolve_unsupported_protocol_raises(tmp_path):
    cfg = {
        "providers": [{"name": "x", "protocol": "grpc", "api_key": "k"}],
        "router": {"default": "x:m"},
    }
    p = tmp_path / "c.json"
    p.write_text(json.dumps(cfg))
    with pytest.raises(AiteError) as ex:
        resolve(p)
    assert ex.value.code == "CONFIG_PROTOCOL_UNSUPPORTED"


# ------------------------------------------------------------------ find_config


def test_find_config_prefers_aite_config_env(tmp_path, monkeypatch):
    explicit = tmp_path / "explicit.json"
    explicit.write_text(json.dumps(_SAMPLE_CONFIG))
    monkeypatch.setenv("AITE_CONFIG", str(explicit))
    # 即使 cwd 下也有一份，AITE_CONFIG 优先
    (tmp_path / ".aite").mkdir()
    (tmp_path / ".aite" / "config.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    found = find_config()
    assert found == explicit


def test_find_config_returns_none_when_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("AITE_CONFIG", raising=False)
    monkeypatch.delenv("AITE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert find_config() is None
