from decimal import Decimal

import pytest
from eth_utils import to_checksum_address

from aite.core.types import TransferIntent, SimResult


ADDR_A = to_checksum_address("0x" + "a" * 40)
ADDR_B = to_checksum_address("0x" + "b" * 40)
ADDR_TOKEN = to_checksum_address("0x" + "c" * 40)


class TestTransferIntent:
    def test_eth_intent_fields(self):
        intent = TransferIntent(
            kind="eth",
            to=ADDR_A,
            amount_base=1_000_000_000_000_000,  # 0.001 ETH wei
            token=None,
            memo=None,
        )
        assert intent.kind == "eth"
        assert intent.to == ADDR_A
        assert intent.amount_base == 1_000_000_000_000_000
        assert intent.token is None

    def test_intent_is_frozen(self):
        import dataclasses
        intent = TransferIntent(
            kind="eth", to=ADDR_A, amount_base=1, token=None, memo=None
        )
        with pytest.raises(dataclasses.FrozenInstanceError):
            intent.amount_base = 999  # type: ignore[misc]

    def test_fingerprint_deterministic(self):
        a = TransferIntent(kind="eth", to=ADDR_A, amount_base=10, token=None, memo="m1")
        b = TransferIntent(kind="eth", to=ADDR_A, amount_base=10, token=None, memo="m2")
        # memo 不参与 fingerprint
        assert a.fingerprint() == b.fingerprint()

    def test_fingerprint_distinguishes_amount(self):
        a = TransferIntent(kind="eth", to=ADDR_A, amount_base=10, token=None, memo=None)
        b = TransferIntent(kind="eth", to=ADDR_A, amount_base=11, token=None, memo=None)
        assert a.fingerprint() != b.fingerprint()

    def test_fingerprint_distinguishes_kind(self):
        a = TransferIntent(kind="eth", to=ADDR_A, amount_base=10, token=None, memo=None)
        b = TransferIntent(
            kind="erc20", to=ADDR_A, amount_base=10, token=ADDR_TOKEN, memo=None
        )
        assert a.fingerprint() != b.fingerprint()

    def test_fingerprint_distinguishes_recipient(self):
        a = TransferIntent(kind="eth", to=ADDR_A, amount_base=10, token=None, memo=None)
        b = TransferIntent(kind="eth", to=ADDR_B, amount_base=10, token=None, memo=None)
        assert a.fingerprint() != b.fingerprint()

    def test_fingerprint_is_hex_string(self):
        intent = TransferIntent(kind="eth", to=ADDR_A, amount_base=1, token=None, memo=None)
        fp = intent.fingerprint()
        assert isinstance(fp, str)
        assert len(fp) == 64  # keccak256 hex
        int(fp, 16)  # parseable


class TestSimResult:
    def test_ok_field(self):
        r = SimResult(
            ok=True,
            gas_estimate=21000,
            fee_wei=420_000_000_000_000,
            balance_before_base=10**18,
            balance_after_base=10**18 - 1_000_000_000_000_000,
            eth_balance_after_wei=10**18 - 1_000_000_000_000_000,
            revert_reason=None,
        )
        assert r.ok is True
        assert r.revert_reason is None


from datetime import datetime, timezone

from aite.core.types import PolicyDecision, PreviewResult


class TestPolicyDecision:
    def test_permit_decision(self):
        d = PolicyDecision(
            allow=True,
            reason="ok",
            code="PERMIT",
            details={},
            requires_confirmation=False,
            confirmation_token=None,
            confirmation_expires_at=None,
        )
        assert d.allow is True
        assert d.code == "PERMIT"

    def test_requires_confirmation_carries_token(self):
        exp = datetime(2026, 4, 20, 12, 5, tzinfo=timezone.utc)
        d = PolicyDecision(
            allow=True,
            reason="needs confirm",
            code="REQUIRES_CONFIRMATION",
            details={"threshold_wei": 10**17},
            requires_confirmation=True,
            confirmation_token="raw_abc",
            confirmation_expires_at=exp,
        )
        assert d.requires_confirmation is True
        assert d.confirmation_token == "raw_abc"
        assert d.confirmation_expires_at == exp

    def test_decision_frozen(self):
        import dataclasses
        d = PolicyDecision(
            allow=False, reason="r", code="PER_TX_CAP_EXCEEDED",
            details={}, requires_confirmation=False,
            confirmation_token=None, confirmation_expires_at=None,
        )
        with pytest.raises(dataclasses.FrozenInstanceError):
            d.allow = True  # type: ignore[misc]


class TestPreviewResult:
    def test_has_decision_and_sim(self):
        d = PolicyDecision(
            allow=True, reason="ok", code="PERMIT", details={},
            requires_confirmation=False,
            confirmation_token=None, confirmation_expires_at=None,
        )
        pr = PreviewResult(decision=d, sim=None)
        assert pr.decision.code == "PERMIT"
        assert pr.sim is None


from aite.core.types import TxRecord, TxRecordDraft, TxStatus


class TestTxRecord:
    def _base_intent(self):
        return TransferIntent(
            kind="eth", to=ADDR_A, amount_base=10**15, token=None, memo=None
        )

    def _base_policy(self):
        return PolicyDecision(
            allow=True, reason="ok", code="PERMIT", details={},
            requires_confirmation=False,
            confirmation_token=None, confirmation_expires_at=None,
        )

    def test_txrecord_has_all_status_values(self):
        from typing import get_args
        args = get_args(TxStatus)
        assert "rejected" in args
        assert "pending_confirmation" in args
        assert "submitted" in args
        assert "confirmed" in args
        assert "failed" in args
        assert "expired" in args
        assert "token_consumed" in args

    def test_draft_missing_chain_fields(self):
        draft = TxRecordDraft(
            turn_id="t1",
            tx_hash=None,
            intent=self._base_intent(),
            sim=None,
            policy=self._base_policy(),
            status="rejected",
            nonce=None,
            prompt_hash=None,
        )
        # draft 不含 prev_hash / entry_hash / timestamp
        assert not hasattr(draft, "prev_hash")
        assert not hasattr(draft, "entry_hash")
        assert not hasattr(draft, "timestamp")

    def test_record_has_chain_fields(self):
        import hashlib
        from datetime import datetime, timezone
        rec = TxRecord(
            turn_id="t1",
            tx_hash=None,
            intent=self._base_intent(),
            sim=None,
            policy=self._base_policy(),
            status="rejected",
            nonce=None,
            prompt_hash=None,
            timestamp=datetime.now(timezone.utc),
            prev_hash="0" * 64,
            entry_hash="1" * 64,
        )
        assert rec.prev_hash == "0" * 64
        assert rec.entry_hash == "1" * 64


from aite.core.types import PolicyConfig


class TestPolicyConfig:
    def test_default_construction(self):
        cfg = PolicyConfig(
            per_tx_cap_wei=10**17,       # 0.1 ETH
            daily_cap_wei=10**18,        # 1 ETH
            erc20_per_tx_cap={},
            erc20_daily_cap={},
            recipient_allowlist=set(),
            token_allowlist=set(),
            rate_limit_per_minute=10,
            require_confirmation_above_wei=10**16,  # 0.01 ETH
        )
        assert cfg.per_tx_cap_wei == 10**17

    def test_is_mutable_dataclass(self):
        """PolicyConfig 不冻结（CLI 可增改白名单）。"""
        cfg = PolicyConfig(
            per_tx_cap_wei=1, daily_cap_wei=1,
            erc20_per_tx_cap={}, erc20_daily_cap={},
            recipient_allowlist=set(), token_allowlist=set(),
            rate_limit_per_minute=1, require_confirmation_above_wei=1,
        )
        cfg.recipient_allowlist.add(ADDR_A)
        assert ADDR_A in cfg.recipient_allowlist
