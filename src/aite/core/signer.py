from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from aite.core.audit import AuditLog
from aite.core.chain import ChainClient
from aite.core.errors import AiteError
from aite.core.policy import PolicyEngine
from aite.core.simulator import Simulator
from aite.core.types import (
    PolicyDecision,
    PreviewResult,
    TransferIntent,
    TxRecord,
    TxRecordDraft,
)
from aite.core.wallet import Keystore

logger = logging.getLogger(__name__)


CONFIRMATION_TTL_SECONDS = 300


def _redact_address(addr: str | None) -> str:
    """Log-safe address: first 6 + last 4 chars."""
    if not addr:
        return "<none>"
    if len(addr) <= 10:
        return addr
    return f"{addr[:6]}...{addr[-4:]}"


def _token_fingerprint(raw_token: str | None) -> str:
    """Log-safe token fingerprint: sha256(token)[:8]. Never log raw."""
    if not raw_token:
        return "<none>"
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()[:8]


class Signer:
    def __init__(
        self,
        keystore: Keystore,
        chain: ChainClient,
        policy: PolicyEngine,
        simulator: Simulator,
        audit: AuditLog,
        lock: threading.Lock | None = None,
    ) -> None:
        self.ks = keystore
        self.chain = chain
        self.policy = policy
        self.simulator = simulator
        self.audit = audit
        self._lock = lock or threading.Lock()

    # ---------------------------------------------------------------- preview
    def preview(self, intent: TransferIntent) -> PreviewResult:
        with self._lock:
            decision = self.policy.evaluate(intent)
            if not decision.allow:
                return PreviewResult(decision=decision, sim=None)
            tx = self._build_tx(intent)
            sim = self.simulator.simulate(intent, tx, self.ks.address)
            return PreviewResult(decision=decision, sim=sim)

    # ---------------------------------------------------------------- execute
    def execute(
        self,
        intent: TransferIntent,
        turn_id: str,
        confirmation_token: str | None = None,
        prompt_hash: str | None = None,
    ) -> TxRecord:
        with self._lock:
            return self._execute_locked(intent, turn_id, confirmation_token, prompt_hash)

    def _execute_locked(
        self,
        intent: TransferIntent,
        turn_id: str,
        confirmation_token: str | None,
        prompt_hash: str | None,
    ) -> TxRecord:
        logger.info(
            "signer.execute.enter turn_id=%s kind=%s amount_base=%d has_token=%s",
            turn_id,
            intent.kind,
            intent.amount_base,
            confirmation_token is not None,
        )

        decision = self.policy.evaluate(intent)
        logger.info(
            "signer.execute.policy turn_id=%s code=%s allow=%s",
            turn_id,
            decision.code,
            decision.allow,
        )

        # 1. policy 拒绝
        if not decision.allow:
            return self._append(
                turn_id, None, intent, None, decision,
                "rejected", None, prompt_hash,
            )

        # 2. 构造 tx + simulate
        tx = self._build_tx(intent)
        sim = self.simulator.simulate(intent, tx, self.ks.address)
        logger.info(
            "signer.execute.sim turn_id=%s ok=%s gas_estimate=%d fee_wei=%d",
            turn_id,
            sim.ok,
            sim.gas_estimate,
            sim.fee_wei,
        )
        if not sim.ok:
            return self._append(
                turn_id, None, intent, sim, decision,
                "failed", None, prompt_hash,
            )

        # 3. 分支 A：要求确认 & 未带 token
        if decision.requires_confirmation and confirmation_token is None:
            raw_token = secrets.token_urlsafe(16)
            expires = datetime.now(UTC) + timedelta(seconds=CONFIRMATION_TTL_SECONDS)
            decision_with_token = replace(
                decision,
                confirmation_token=raw_token,
                confirmation_expires_at=expires,
            )
            logger.info(
                "signer.execute.pending turn_id=%s token_fp=%s expires_at=%s",
                turn_id,
                _token_fingerprint(raw_token),
                expires.isoformat(),
            )
            return self._append(
                turn_id, None, intent, sim, decision_with_token,
                "pending_confirmation", None, prompt_hash,
            )

        # 4. 分支 B：带 token 重提
        if decision.requires_confirmation and confirmation_token is not None:
            check = self._check_confirmation(turn_id, intent, confirmation_token)
            if check is not None:
                logger.info(
                    "signer.execute.token_check turn_id=%s outcome=%s",
                    turn_id,
                    check.code,
                )
                return self._append(
                    turn_id, None, intent, sim, check,
                    "rejected", None, prompt_hash,
                )
            logger.info(
                "signer.execute.token_check turn_id=%s outcome=PERMIT",
                turn_id,
            )
            # token 消费 —— 单独一条审计条目
            self._append(
                turn_id, None, intent, sim, decision,
                "token_consumed", None, prompt_hash,
            )

        # 5. 签名 + 广播
        try:
            tx["nonce"] = self.chain.get_nonce(self.ks.address, pending=True)
            max_fee, tip = self.chain.suggest_fees()
            tx["maxFeePerGas"] = max_fee
            tx["maxPriorityFeePerGas"] = tip
            if "gas" not in tx:
                tx["gas"] = sim.gas_estimate
            logger.info(
                "signer.execute.broadcast turn_id=%s nonce=%d to=%s amount_base=%d",
                turn_id,
                tx["nonce"],
                _redact_address(intent.to),
                intent.amount_base,
            )
            signed = self.ks.sign_transaction(tx)
            tx_hash = self.chain.send_raw(signed.raw_transaction)
        except AiteError as e:
            reject = replace(decision, allow=False, code=e.code, reason=e.message)
            logger.warning(
                "signer.execute.broadcast_failed turn_id=%s code=%s",
                turn_id,
                e.code,
            )
            return self._append(
                turn_id, None, intent, sim, reject,
                "failed", None, prompt_hash,
            )

        logger.info(
            "signer.execute.submitted turn_id=%s tx_hash=%s",
            turn_id,
            tx_hash,
        )
        return self._append(
            turn_id, tx_hash, intent, sim, decision,
            "submitted", tx["nonce"], prompt_hash,
        )

    # ---------------------------------------------------------------- helpers
    def _build_tx(self, intent: TransferIntent) -> dict:
        if intent.kind == "eth":
            return self.chain.build_eth_transfer(
                intent.to, intent.amount_base, self.ks.address
            )
        return self.chain.build_erc20_transfer(
            intent.token, intent.to, intent.amount_base, self.ks.address
        )

    def _check_confirmation(
        self, turn_id: str, intent: TransferIntent, raw_token: str
    ) -> PolicyDecision | None:
        """返回 None 表示校验通过；否则返回错误 PolicyDecision."""
        history = self.audit.iter_by_turn(turn_id)
        pending = [r for r in history if r.status == "pending_confirmation"]
        if not pending:
            return self._reject(
                "CONFIRMATION_NOT_FOUND",
                f"no pending confirmation for turn {turn_id}",
            )
        pending_latest = pending[-1]

        # 已有终态判定（已消费/过期/被拒）
        terminal_after_pending = [
            r for r in history
            if r.status in ("token_consumed", "submitted", "confirmed", "failed", "expired")
            and r.timestamp > pending_latest.timestamp
        ]
        if terminal_after_pending:
            return self._reject(
                "CONFIRMATION_ALREADY_USED",
                "token already consumed or pending expired",
            )

        # 过期
        expires = pending_latest.policy.confirmation_expires_at
        if expires and datetime.now(UTC) > expires:
            # 追加 expired 条目（释放 cap）
            self._append(
                turn_id, None, pending_latest.intent, pending_latest.sim,
                pending_latest.policy, "expired", None, None,
            )
            return self._reject(
                "CONFIRMATION_EXPIRED", "token expired; cap released"
            )

        # Intent fingerprint 匹配
        if intent.fingerprint() != pending_latest.intent.fingerprint():
            return self._reject(
                "CONFIRMATION_INTENT_MISMATCH",
                "resubmitted intent differs from pending",
            )

        # Token 匹配（对比 sha256 hex —— 审计层存的是 hash）
        hashed = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        stored = pending_latest.policy.confirmation_token
        if hashed != stored:
            return self._reject(
                "CONFIRMATION_TOKEN_INVALID", "token does not match"
            )

        return None

    def _reject(self, code: str, reason: str) -> PolicyDecision:
        return PolicyDecision(
            allow=False,
            reason=reason,
            code=code,
            details={},
            requires_confirmation=False,
            confirmation_token=None,
            confirmation_expires_at=None,
        )

    def _append(
        self,
        turn_id: str,
        tx_hash: str | None,
        intent: TransferIntent,
        sim,
        policy: PolicyDecision,
        status: str,
        nonce: int | None,
        prompt_hash: str | None,
    ) -> TxRecord:
        draft = TxRecordDraft(
            turn_id=turn_id,
            tx_hash=tx_hash,
            intent=intent,
            sim=sim,
            policy=policy,
            status=status,
            nonce=nonce,
            prompt_hash=prompt_hash,
        )
        return self.audit.append(draft)
