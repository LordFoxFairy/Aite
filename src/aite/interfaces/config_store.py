"""PolicyConfig JSON 持久化仓库（infrastructure-layer repository）。

DDD 定位：
    本模块属于 infrastructure 层，封装 ``PolicyConfig`` 聚合根的持久化细节
    （本地 JSON 文件 IO）。domain/application 层通过 ``ConfigStore`` 这个
    repository 接口读取或更新策略，不关心 JSON schema、文件路径、白名单如何
    序列化等实现细节。

文件格式为 UTF-8 JSON，含 ``version`` 字段便于未来 schema 升级。
白名单在磁盘上以有序 list 存储，内存中使用 ``set``。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from eth_typing import ChecksumAddress
from eth_utils import to_checksum_address

from aite.core.errors import AiteError
from aite.core.types import PolicyConfig

logger = logging.getLogger(__name__)

# 当前磁盘 schema 版本。后续若字段变动，应在读写时做向后兼容。
_CURRENT_VERSION = 1

# 默认值常量（首次启动的保守配置）。
_DEFAULT_PER_TX_CAP_WEI = 10**17           # 0.1 ETH
_DEFAULT_DAILY_CAP_WEI = 5 * 10**17        # 0.5 ETH
_DEFAULT_RATE_LIMIT_PER_MINUTE = 10
_DEFAULT_REQUIRE_CONFIRMATION_WEI = 10**16  # 0.01 ETH


class ConfigStore:
    """PolicyConfig 在本地 JSON 文件上的 repository。

    该类负责：

    * ``load()``：读取文件；若不存在则写入默认配置并返回。
    * ``save(cfg)``：整体覆盖式写回。
    * 一组语义化的 mutator（如 ``add_recipient``）：读-改-写-返回新 config。

    线程/进程并发：当前实现假设单进程 CLI 场景，未使用文件锁。如有并发需求，
    可引入 ``fcntl`` 锁（参考 ``aite.core.audit.AuditLog``）。
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    # ---------- 默认值 ----------

    @classmethod
    def default_config(cls) -> PolicyConfig:
        """返回首次启动的默认 PolicyConfig（空白名单 + 保守 cap）。"""
        return PolicyConfig(
            per_tx_cap_wei=_DEFAULT_PER_TX_CAP_WEI,
            daily_cap_wei=_DEFAULT_DAILY_CAP_WEI,
            erc20_per_tx_cap={},
            erc20_daily_cap={},
            recipient_allowlist=set(),
            token_allowlist=set(),
            rate_limit_per_minute=_DEFAULT_RATE_LIMIT_PER_MINUTE,
            require_confirmation_above_wei=_DEFAULT_REQUIRE_CONFIRMATION_WEI,
        )

    # ---------- load / save ----------

    def load(self) -> PolicyConfig:
        """读取并反序列化 PolicyConfig。

        * 若文件不存在：写入默认并返回默认。
        * 若文件存在但 JSON 损坏 / 缺字段：抛 ``AiteError``。
        """
        if not self.path.exists():
            cfg = self.default_config()
            self.save(cfg)
            logger.info("config.load missing, wrote default at path=%s", self.path)
            return cfg

        try:
            raw = self.path.read_text(encoding="utf-8")
            obj = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            raise AiteError(
                "CONFIG_CORRUPT",
                f"policy config file is not valid JSON: {self.path}",
                details={"path": str(self.path)},
            ) from exc

        try:
            cfg = _deserialize(obj)
        except (KeyError, TypeError, ValueError) as exc:
            raise AiteError(
                "CONFIG_SCHEMA_INVALID",
                f"policy config schema invalid: {exc}",
                details={"path": str(self.path)},
            ) from exc

        logger.info(
            "config.load ok path=%s version=%s",
            self.path,
            obj.get("version"),
        )
        return cfg

    def save(self, cfg: PolicyConfig) -> None:
        """把 PolicyConfig 整体写回磁盘（覆盖式）。

        自动创建父目录（如 ``~/.aite``）。出于隐私考虑，日志里不打印白名单内容，
        只打印版本号与路径。
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = _serialize(cfg)
        serialized = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False)
        self.path.write_text(serialized + "\n", encoding="utf-8")
        logger.info(
            "config.save ok path=%s version=%d",
            self.path,
            _CURRENT_VERSION,
        )

    # ---------- mutators（读-改-写）----------

    def add_recipient(self, addr: ChecksumAddress) -> PolicyConfig:
        """把一个地址加入 recipient_allowlist 并持久化，返回新的 PolicyConfig。"""
        addr = _ensure_checksum(addr)
        cfg = self.load()
        new_allow = set(cfg.recipient_allowlist)
        new_allow.add(addr)
        cfg.recipient_allowlist = new_allow
        self.save(cfg)
        return cfg

    def add_token(self, addr: ChecksumAddress) -> PolicyConfig:
        """把一个 ERC-20 合约地址加入 token_allowlist 并持久化。"""
        addr = _ensure_checksum(addr)
        cfg = self.load()
        new_allow = set(cfg.token_allowlist)
        new_allow.add(addr)
        cfg.token_allowlist = new_allow
        self.save(cfg)
        return cfg

    def set_per_tx_cap_wei(self, wei: int) -> PolicyConfig:
        """更新 ETH 单笔上限（单位 wei）。"""
        _ensure_non_negative(wei, "per_tx_cap_wei")
        cfg = self.load()
        cfg.per_tx_cap_wei = int(wei)
        self.save(cfg)
        return cfg

    def set_daily_cap_wei(self, wei: int) -> PolicyConfig:
        """更新 ETH 日累计上限（单位 wei）。"""
        _ensure_non_negative(wei, "daily_cap_wei")
        cfg = self.load()
        cfg.daily_cap_wei = int(wei)
        self.save(cfg)
        return cfg

    def set_require_confirmation_above_wei(self, wei: int) -> PolicyConfig:
        """更新需人工确认的 ETH 阈值（单位 wei）。"""
        _ensure_non_negative(wei, "require_confirmation_above_wei")
        cfg = self.load()
        cfg.require_confirmation_above_wei = int(wei)
        self.save(cfg)
        return cfg

    def set_erc20_per_tx_cap(
        self, token: ChecksumAddress, amount_base: int
    ) -> PolicyConfig:
        """为指定 ERC-20 token 设置单笔上限（token 最小单位）。"""
        token = _ensure_checksum(token)
        _ensure_non_negative(amount_base, "erc20_per_tx_cap")
        cfg = self.load()
        new_map = dict(cfg.erc20_per_tx_cap)
        new_map[token] = int(amount_base)
        cfg.erc20_per_tx_cap = new_map
        self.save(cfg)
        return cfg

    def set_erc20_daily_cap(
        self, token: ChecksumAddress, amount_base: int
    ) -> PolicyConfig:
        """为指定 ERC-20 token 设置日累计上限（token 最小单位）。"""
        token = _ensure_checksum(token)
        _ensure_non_negative(amount_base, "erc20_daily_cap")
        cfg = self.load()
        new_map = dict(cfg.erc20_daily_cap)
        new_map[token] = int(amount_base)
        cfg.erc20_daily_cap = new_map
        self.save(cfg)
        return cfg


# ---------- 序列化辅助 ----------

def _serialize(cfg: PolicyConfig) -> dict[str, Any]:
    """PolicyConfig → 可 JSON 化的 dict。白名单排序后输出，便于 diff/review。"""
    return {
        "version": _CURRENT_VERSION,
        "per_tx_cap_wei": int(cfg.per_tx_cap_wei),
        "daily_cap_wei": int(cfg.daily_cap_wei),
        "erc20_per_tx_cap": {k: int(v) for k, v in cfg.erc20_per_tx_cap.items()},
        "erc20_daily_cap": {k: int(v) for k, v in cfg.erc20_daily_cap.items()},
        "recipient_allowlist": sorted(cfg.recipient_allowlist),
        "token_allowlist": sorted(cfg.token_allowlist),
        "rate_limit_per_minute": int(cfg.rate_limit_per_minute),
        "require_confirmation_above_wei": int(cfg.require_confirmation_above_wei),
    }


def _deserialize(obj: dict[str, Any]) -> PolicyConfig:
    """JSON dict → PolicyConfig。显式强类型转换 + checksum 化地址。"""
    # 目前只识别 version=1；未来可以在这里做 migration 分派。
    version = obj.get("version")
    if version != _CURRENT_VERSION:
        raise ValueError(f"unsupported config version: {version!r}")

    recipient_allowlist = {
        _ensure_checksum(a) for a in obj["recipient_allowlist"]
    }
    token_allowlist = {_ensure_checksum(a) for a in obj["token_allowlist"]}
    erc20_per_tx_cap = {
        _ensure_checksum(k): int(v) for k, v in obj["erc20_per_tx_cap"].items()
    }
    erc20_daily_cap = {
        _ensure_checksum(k): int(v) for k, v in obj["erc20_daily_cap"].items()
    }

    return PolicyConfig(
        per_tx_cap_wei=int(obj["per_tx_cap_wei"]),
        daily_cap_wei=int(obj["daily_cap_wei"]),
        erc20_per_tx_cap=erc20_per_tx_cap,
        erc20_daily_cap=erc20_daily_cap,
        recipient_allowlist=recipient_allowlist,
        token_allowlist=token_allowlist,
        rate_limit_per_minute=int(obj["rate_limit_per_minute"]),
        require_confirmation_above_wei=int(obj["require_confirmation_above_wei"]),
    )


def _ensure_checksum(addr: str) -> ChecksumAddress:
    """将任意形式的地址字符串规范化为 EIP-55 checksum 形式。"""
    return to_checksum_address(addr)


def _ensure_non_negative(value: int, field: str) -> None:
    if int(value) < 0:
        raise ValueError(f"{field} must be non-negative, got {value}")
