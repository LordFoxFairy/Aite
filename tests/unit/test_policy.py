from datetime import UTC, datetime, timedelta

import pytest
from eth_utils import to_checksum_address

from aite.core.audit import AuditLog
from aite.core.policy import PolicyEngine
from aite.core.types import (
    PolicyConfig,
    PolicyDecision,
    TransferIntent,
    TxRecordDraft,
)

ADDR_ALICE = to_checksum_address("0x" + "a" * 40)
ADDR_BOB = to_checksum_address("0x" + "b" * 40)
ADDR_EVIL = to_checksum_address("0x" + "e" * 40)
ADDR_USDC = to_checksum_address("0x" + "c" * 40)


@pytest.fixture
def cfg():
    return PolicyConfig(
        per_tx_cap_wei=5 * 10**17,       # 0.5 ETH 单笔
        daily_cap_wei=5 * 10**17,        # 0.5 ETH 日累计（与 per_tx 相等也可）
        erc20_per_tx_cap={ADDR_USDC: 10_000_000},
        erc20_daily_cap={ADDR_USDC: 100_000_000},
        recipient_allowlist={ADDR_ALICE, ADDR_BOB},
        token_allowlist={ADDR_USDC},
        rate_limit_per_minute=5,
        require_confirmation_above_wei=5 * 10**16,
    )


@pytest.fixture
def audit(tmp_path):
    return AuditLog(tmp_path / "audit.jsonl")


@pytest.fixture
def now():
    return datetime(2026, 4, 20, 12, 0, 0, tzinfo=UTC)


def _eth_intent(to, amount):
    return TransferIntent(kind="eth", to=to, amount_base=amount, token=None, memo=None)


def _erc20_intent(to, amount, token=ADDR_USDC):
    return TransferIntent(kind="erc20", to=to, amount_base=amount, token=token, memo=None)


class TestPolicyPermits:
    def test_small_eth_to_allowlisted_permitted(self, cfg, audit, now):
        p = PolicyEngine(cfg, audit, clock=lambda: now)
        d = p.evaluate(_eth_intent(ADDR_ALICE, 10**15))
        assert d.allow is True and d.code == "PERMIT"

    def test_large_eth_requires_confirmation(self, cfg, audit, now):
        p = PolicyEngine(cfg, audit, clock=lambda: now)
        d = p.evaluate(_eth_intent(ADDR_ALICE, 8 * 10**16))  # > require_confirmation_above_wei
        assert d.allow is True and d.code == "REQUIRES_CONFIRMATION"
        assert d.requires_confirmation is True

    def test_erc20_always_requires_confirmation(self, cfg, audit, now):
        p = PolicyEngine(cfg, audit, clock=lambda: now)
        d = p.evaluate(_erc20_intent(ADDR_ALICE, 1_000_000))
        assert d.requires_confirmation is True


class TestPolicyRejects:
    def test_recipient_not_allowlisted(self, cfg, audit, now):
        p = PolicyEngine(cfg, audit, clock=lambda: now)
        d = p.evaluate(_eth_intent(ADDR_EVIL, 10**15))
        assert d.allow is False and d.code == "RECIPIENT_NOT_ALLOWLISTED"

    def test_per_tx_cap_exceeded(self, cfg, audit, now):
        p = PolicyEngine(cfg, audit, clock=lambda: now)
        # cfg.per_tx_cap_wei = 5e17；用 6e17 触发超限
        d = p.evaluate(_eth_intent(ADDR_ALICE, 6 * 10**17))
        assert d.allow is False and d.code == "PER_TX_CAP_EXCEEDED"

    def test_token_not_allowlisted(self, cfg, audit, now):
        other_token = to_checksum_address("0x" + "d" * 40)
        p = PolicyEngine(cfg, audit, clock=lambda: now)
        d = p.evaluate(_erc20_intent(ADDR_ALICE, 1_000_000, token=other_token))
        assert d.allow is False and d.code == "TOKEN_NOT_ALLOWLISTED"

    def test_daily_cap_accumulation(self, cfg, audit, now):
        """写两条 submitted，第三条累加超 daily_cap。"""
        for i, amt in enumerate([2 * 10**17, 2 * 10**17]):
            draft = TxRecordDraft(
                turn_id=f"t_{i}_{amt}", tx_hash=None,
                intent=_eth_intent(ADDR_ALICE, amt), sim=None,
                policy=PolicyDecision(
                    allow=True, reason="", code="PERMIT", details={},
                    requires_confirmation=False,
                    confirmation_token=None, confirmation_expires_at=None,
                ),
                status="submitted", nonce=None, prompt_hash=None,
            )
            audit.append(draft)
        p = PolicyEngine(cfg, audit, clock=lambda: now)
        d = p.evaluate(_eth_intent(ADDR_ALICE, 2 * 10**17))  # 累计 6*10^17 > 5*10^17 cap
        assert d.allow is False and d.code == "DAILY_CAP_EXCEEDED"

    def test_expired_pending_releases_cap(self, cfg, audit):
        """pending_confirmation 写入后加 expired，额度应释放。"""
        policy = PolicyDecision(
            allow=True, reason="", code="REQUIRES_CONFIRMATION",
            details={}, requires_confirmation=True,
            confirmation_token="raw_xxx",
            confirmation_expires_at=None,
        )
        draft1 = TxRecordDraft(
            turn_id="tX", tx_hash=None,
            intent=_eth_intent(ADDR_ALICE, 4 * 10**17), sim=None,
            policy=policy, status="pending_confirmation", nonce=None,
            prompt_hash=None,
        )
        audit.append(draft1)
        # 未 expired 时：第二笔 2*10^17 让累计 6*10^17 > cap
        now = datetime(2026, 4, 20, 12, 0, tzinfo=UTC)
        p1 = PolicyEngine(cfg, audit, clock=lambda: now)
        d1 = p1.evaluate(_eth_intent(ADDR_ALICE, 2 * 10**17))
        assert d1.code == "DAILY_CAP_EXCEEDED"
        # 再写 expired 条目
        draft_exp = TxRecordDraft(
            turn_id="tX", tx_hash=None,
            intent=_eth_intent(ADDR_ALICE, 4 * 10**17), sim=None,
            policy=policy, status="expired", nonce=None, prompt_hash=None,
        )
        audit.append(draft_exp)
        p2 = PolicyEngine(cfg, audit, clock=lambda: now)
        d2 = p2.evaluate(_eth_intent(ADDR_ALICE, 2 * 10**17))
        assert d2.allow is True

    def test_rate_limit(self, cfg, audit):
        """同分钟内写 5 条 submitted，第 6 条应被 rate limit。"""
        for i in range(5):
            draft = TxRecordDraft(
                turn_id=f"rt_{i}", tx_hash=None,
                intent=_eth_intent(ADDR_ALICE, 10**15), sim=None,
                policy=PolicyDecision(
                    allow=True, reason="", code="PERMIT", details={},
                    requires_confirmation=False,
                    confirmation_token=None, confirmation_expires_at=None,
                ),
                status="submitted", nonce=None, prompt_hash=None,
            )
            audit.append(draft)
        # Audit writes real-time timestamps; align clock with real time so the
        # 1-minute rate-limit window covers the records we just appended.
        real_now = datetime.now(UTC)
        p = PolicyEngine(cfg, audit, clock=lambda: real_now + timedelta(seconds=30))
        d = p.evaluate(_eth_intent(ADDR_ALICE, 10**15))
        assert d.code == "RATE_LIMIT"
