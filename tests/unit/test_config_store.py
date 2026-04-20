from __future__ import annotations

import json

import pytest
from eth_utils import to_checksum_address

from aite.core.errors import AiteError
from aite.core.types import PolicyConfig
from aite.interfaces.config_store import ConfigStore

ADDR_ALICE = to_checksum_address("0x" + "a" * 40)
ADDR_BOB = to_checksum_address("0x" + "b" * 40)
ADDR_USDC = to_checksum_address("0x" + "c" * 40)


def test_first_load_writes_default_and_returns_it(tmp_path):
    """首次 load 目标路径不存在 → 写入默认值文件并返回默认 PolicyConfig。"""
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    assert not path.exists()

    cfg = store.load()

    assert path.exists(), "load() 应在文件不存在时写入默认配置"
    assert isinstance(cfg, PolicyConfig)
    # 默认值断言（plan 指定）
    assert cfg.per_tx_cap_wei == 10**17
    assert cfg.daily_cap_wei == 5 * 10**17
    assert cfg.erc20_per_tx_cap == {}
    assert cfg.erc20_daily_cap == {}
    assert cfg.recipient_allowlist == set()
    assert cfg.token_allowlist == set()
    assert cfg.rate_limit_per_minute == 10
    assert cfg.require_confirmation_above_wei == 10**16


def test_save_then_load_round_trip(tmp_path):
    """save/load 对所有字段保持等值。"""
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    cfg = PolicyConfig(
        per_tx_cap_wei=2 * 10**17,
        daily_cap_wei=10**18,
        erc20_per_tx_cap={ADDR_USDC: 10_000_000},
        erc20_daily_cap={ADDR_USDC: 100_000_000},
        recipient_allowlist={ADDR_ALICE, ADDR_BOB},
        token_allowlist={ADDR_USDC},
        rate_limit_per_minute=30,
        require_confirmation_above_wei=5 * 10**16,
    )
    store.save(cfg)
    loaded = store.load()
    assert loaded == cfg


def test_add_recipient_persists_and_reloads(tmp_path):
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    store.load()  # 初始化默认
    updated = store.add_recipient(ADDR_ALICE)
    assert ADDR_ALICE in updated.recipient_allowlist

    # 新实例同路径 → 能读到
    other = ConfigStore(path)
    reloaded = other.load()
    assert ADDR_ALICE in reloaded.recipient_allowlist


def test_add_token_persists(tmp_path):
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    store.load()
    updated = store.add_token(ADDR_USDC)
    assert ADDR_USDC in updated.token_allowlist

    reloaded = ConfigStore(path).load()
    assert ADDR_USDC in reloaded.token_allowlist


def test_set_per_tx_cap_wei_persists(tmp_path):
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    store.load()
    updated = store.set_per_tx_cap_wei(3 * 10**17)
    assert updated.per_tx_cap_wei == 3 * 10**17

    reloaded = ConfigStore(path).load()
    assert reloaded.per_tx_cap_wei == 3 * 10**17


def test_set_daily_cap_wei_persists(tmp_path):
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    store.load()
    updated = store.set_daily_cap_wei(2 * 10**18)
    assert updated.daily_cap_wei == 2 * 10**18

    reloaded = ConfigStore(path).load()
    assert reloaded.daily_cap_wei == 2 * 10**18


def test_set_require_confirmation_above_wei_persists(tmp_path):
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    store.load()
    updated = store.set_require_confirmation_above_wei(7 * 10**16)
    assert updated.require_confirmation_above_wei == 7 * 10**16
    reloaded = ConfigStore(path).load()
    assert reloaded.require_confirmation_above_wei == 7 * 10**16


def test_set_erc20_caps_persist(tmp_path):
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    store.load()
    store.set_erc20_per_tx_cap(ADDR_USDC, 10_000_000)
    updated = store.set_erc20_daily_cap(ADDR_USDC, 100_000_000)
    assert updated.erc20_per_tx_cap[ADDR_USDC] == 10_000_000
    assert updated.erc20_daily_cap[ADDR_USDC] == 100_000_000

    reloaded = ConfigStore(path).load()
    assert reloaded.erc20_per_tx_cap[ADDR_USDC] == 10_000_000
    assert reloaded.erc20_daily_cap[ADDR_USDC] == 100_000_000


def test_corrupted_json_raises_aite_error(tmp_path):
    """文件存在但内容非合法 JSON → 抛 AiteError。"""
    path = tmp_path / "policy.json"
    path.write_text("{not valid json", encoding="utf-8")
    store = ConfigStore(path)
    with pytest.raises(AiteError):
        store.load()


def test_cross_instance_roundtrip(tmp_path):
    """一个实例 save，另一个新实例 load。"""
    path = tmp_path / "policy.json"
    cfg = PolicyConfig(
        per_tx_cap_wei=123,
        daily_cap_wei=4567,
        erc20_per_tx_cap={ADDR_USDC: 9},
        erc20_daily_cap={ADDR_USDC: 99},
        recipient_allowlist={ADDR_ALICE},
        token_allowlist={ADDR_USDC},
        rate_limit_per_minute=5,
        require_confirmation_above_wei=42,
    )
    ConfigStore(path).save(cfg)

    other = ConfigStore(path)
    loaded = other.load()
    assert loaded == cfg


def test_json_file_schema_contains_version(tmp_path):
    """磁盘 JSON 应包含 version 字段，便于未来升级。"""
    path = tmp_path / "policy.json"
    store = ConfigStore(path)
    store.load()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw.get("version") == 1
    # recipient_allowlist 持久化为 list 而不是 set
    assert isinstance(raw["recipient_allowlist"], list)
    assert isinstance(raw["token_allowlist"], list)


def test_default_config_classmethod_matches_load_default(tmp_path):
    path = tmp_path / "policy.json"
    expected = ConfigStore.default_config()
    cfg = ConfigStore(path).load()
    assert cfg == expected
