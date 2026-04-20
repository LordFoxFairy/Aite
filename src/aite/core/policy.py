from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from aite.core.audit import AuditLog
from aite.core.types import (
    PolicyConfig,
    PolicyDecision,
    TransferIntent,
    TxRecord,
)

logger = logging.getLogger(__name__)


_COUNTED_STATUSES = {"pending_confirmation", "submitted", "confirmed"}


def _default_clock() -> datetime:
    return datetime.now(UTC)


def _redact_address(addr: str | None) -> str:
    """Log-safe address: first 6 + last 4 chars (no full address in logs)."""
    if not addr:
        return "<none>"
    if len(addr) <= 10:
        return addr
    return f"{addr[:6]}...{addr[-4:]}"


class PolicyEngine:
    def __init__(
        self,
        config: PolicyConfig,
        audit: AuditLog,
        clock: Callable[[], datetime] = _default_clock,
    ) -> None:
        self.config = config
        self.audit = audit
        self.clock = clock

    def evaluate(self, intent: TransferIntent) -> PolicyDecision:
        decision = self._evaluate(intent)
        # Structured log: kind, amount_base, code, allow, redacted recipient.
        # Do NOT log memo (may carry sensitive context) nor full recipient.
        logger.info(
            "policy.evaluate kind=%s amount_base=%d to=%s code=%s allow=%s",
            intent.kind,
            intent.amount_base,
            _redact_address(intent.to),
            decision.code,
            decision.allow,
        )
        return decision

    def _evaluate(self, intent: TransferIntent) -> PolicyDecision:
        # 1. 收款人白名单
        if intent.to not in self.config.recipient_allowlist:
            return self._reject(
                "RECIPIENT_NOT_ALLOWLISTED",
                f"recipient {intent.to} not in allowlist",
                {"recipient": intent.to},
            )

        # 2. 代币白名单（ERC-20 专用）
        if intent.kind == "erc20" and intent.token not in self.config.token_allowlist:
            return self._reject(
                "TOKEN_NOT_ALLOWLISTED",
                f"token {intent.token} not in allowlist",
                {"token": intent.token},
            )

        # 3. 单笔上限
        per_cap = self._per_tx_cap(intent)
        if intent.amount_base > per_cap:
            return self._reject(
                "PER_TX_CAP_EXCEEDED",
                f"amount {intent.amount_base} > per-tx cap {per_cap}",
                {"amount": intent.amount_base, "cap": per_cap},
            )

        # 4. 日累计
        used_24h = self._aggregate_24h(intent)
        daily_cap = self._daily_cap(intent)
        if used_24h + intent.amount_base > daily_cap:
            return self._reject(
                "DAILY_CAP_EXCEEDED",
                f"daily usage {used_24h} + {intent.amount_base} > {daily_cap}",
                {"used_24h": used_24h, "cap": daily_cap},
            )

        # 5. 速率限制
        if self._tx_count_last_minute() >= self.config.rate_limit_per_minute:
            return self._reject(
                "RATE_LIMIT",
                f"rate limit {self.config.rate_limit_per_minute}/min",
                {"rate_limit": self.config.rate_limit_per_minute},
            )

        # 6. 是否需要确认
        if self._requires_confirmation(intent):
            return PolicyDecision(
                allow=True,
                reason="requires user confirmation",
                code="REQUIRES_CONFIRMATION",
                details={"threshold_wei": self.config.require_confirmation_above_wei},
                requires_confirmation=True,
                confirmation_token=None,  # Signer 生成
                confirmation_expires_at=None,
            )

        return PolicyDecision(
            allow=True,
            reason="within policy",
            code="PERMIT",
            details={},
            requires_confirmation=False,
            confirmation_token=None,
            confirmation_expires_at=None,
        )

    def _requires_confirmation(self, intent: TransferIntent) -> bool:
        if intent.kind == "erc20":
            return True  # ERC-20 始终要求确认（spec §4.4）
        return intent.amount_base >= self.config.require_confirmation_above_wei

    def _per_tx_cap(self, intent: TransferIntent) -> int:
        if intent.kind == "eth":
            return self.config.per_tx_cap_wei
        return self.config.erc20_per_tx_cap.get(intent.token, 0)

    def _daily_cap(self, intent: TransferIntent) -> int:
        if intent.kind == "eth":
            return self.config.daily_cap_wei
        return self.config.erc20_daily_cap.get(intent.token, 0)

    def _aggregate_24h(self, intent: TransferIntent) -> int:
        now = self.clock()
        since = now - timedelta(hours=24)
        records = list(self.audit.iter_since(since))
        # 按 turn_id 分组取终态
        terminals: dict[str, TxRecord] = {}
        for r in records:
            terminals[r.turn_id] = r  # iter_since 按时间顺序，后写后覆盖
        total = 0
        for r in terminals.values():
            if r.status not in _COUNTED_STATUSES:
                continue
            if intent.kind != r.intent.kind:
                continue
            if intent.kind == "erc20" and r.intent.token != intent.token:
                continue
            total += r.intent.amount_base
        return total

    def _tx_count_last_minute(self) -> int:
        now = self.clock()
        since = now - timedelta(minutes=1)
        records = list(self.audit.iter_since(since))
        terminals: dict[str, TxRecord] = {}
        for r in records:
            terminals[r.turn_id] = r
        return sum(1 for r in terminals.values() if r.status in _COUNTED_STATUSES)

    def _reject(self, code: str, reason: str, details: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            allow=False,
            reason=reason,
            code=code,
            details=details,
            requires_confirmation=False,
            confirmation_token=None,
            confirmation_expires_at=None,
        )
