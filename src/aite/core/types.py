from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from eth_typing import ChecksumAddress
from eth_utils import keccak


@dataclass(frozen=True)
class TransferIntent:
    kind: Literal["eth", "erc20"]
    to: ChecksumAddress
    amount_base: int                    # ETH: wei; ERC-20: token smallest unit
    token: ChecksumAddress | None       # ERC-20 contract, None for ETH
    memo: str | None                    # 不参与 fingerprint

    def fingerprint(self) -> str:
        """True Ethereum keccak-256 fingerprint bound to (kind, to, amount_base, token)."""
        canonical = f"{self.kind}|{self.to}|{self.amount_base}|{self.token or ''}"
        return keccak(canonical.encode("utf-8")).hex()


@dataclass(frozen=True)
class SimResult:
    ok: bool
    gas_estimate: int
    fee_wei: int
    balance_before_base: int
    balance_after_base: int
    eth_balance_after_wei: int
    revert_reason: str | None


@dataclass(frozen=True)
class PolicyDecision:
    allow: bool
    reason: str
    code: str
    details: dict[str, Any]
    requires_confirmation: bool
    confirmation_token: str | None         # raw in-memory; sha256 hex in audit
    confirmation_expires_at: datetime | None


@dataclass(frozen=True)
class PreviewResult:
    decision: "PolicyDecision"
    sim: "SimResult | None"


TxStatus = Literal[
    "rejected",
    "pending_confirmation",
    "submitted",
    "confirmed",
    "failed",
    "expired",
    "token_consumed",
]


@dataclass(frozen=True)
class TxRecordDraft:
    """TxRecord 去掉审计链字段；由 AuditLog.append 补全。"""
    turn_id: str
    tx_hash: str | None
    intent: TransferIntent
    sim: SimResult | None
    policy: PolicyDecision
    status: TxStatus
    nonce: int | None
    prompt_hash: str | None


@dataclass(frozen=True)
class TxRecord:
    turn_id: str
    tx_hash: str | None
    intent: TransferIntent
    sim: SimResult | None
    policy: PolicyDecision
    status: TxStatus
    nonce: int | None
    prompt_hash: str | None
    timestamp: datetime
    prev_hash: str                       # 64 hex chars
    entry_hash: str                      # 64 hex chars


@dataclass
class PolicyConfig:
    per_tx_cap_wei: int                              # ETH 单笔上限
    daily_cap_wei: int                               # ETH 日累计
    erc20_per_tx_cap: dict[ChecksumAddress, int]
    erc20_daily_cap: dict[ChecksumAddress, int]
    recipient_allowlist: set[ChecksumAddress]
    token_allowlist: set[ChecksumAddress]
    rate_limit_per_minute: int
    require_confirmation_above_wei: int              # ETH；ERC-20 始终需确认
