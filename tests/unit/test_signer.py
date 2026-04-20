import threading
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from eth_utils import to_checksum_address

from aite.core.audit import AuditLog
from aite.core.policy import PolicyEngine
from aite.core.signer import Signer
from aite.core.types import (
    PolicyConfig,
    TransferIntent,
)

ADDR_ALICE = to_checksum_address("0x" + "a" * 40)
ADDR_EVIL = to_checksum_address("0x" + "e" * 40)


@pytest.fixture
def cfg():
    return PolicyConfig(
        per_tx_cap_wei=10**18,
        daily_cap_wei=10**19,
        erc20_per_tx_cap={},
        erc20_daily_cap={},
        recipient_allowlist={ADDR_ALICE},
        token_allowlist=set(),
        rate_limit_per_minute=100,
        require_confirmation_above_wei=10**17,
    )


@pytest.fixture
def mock_chain():
    ch = MagicMock()
    ch.build_eth_transfer.return_value = {
        "to": ADDR_ALICE,
        "value": 10**15,
        "chainId": 11155111,
        "type": 2,
    }
    ch.estimate_gas.return_value = 21000
    ch.suggest_fees.return_value = (30 * 10**9, 2 * 10**9)
    ch.get_balance.return_value = 10**18
    ch.eth_call.return_value = b""
    ch.get_nonce.return_value = 0
    ch.send_raw.return_value = "0x" + "ab" * 32
    return ch


@pytest.fixture
def mock_ks():
    ks = MagicMock()
    ks.address = to_checksum_address("0x" + "1" * 40)
    signed = MagicMock()
    signed.raw_transaction = b"raw"
    ks.sign_transaction.return_value = signed
    return ks


@pytest.fixture
def signer(cfg, mock_chain, mock_ks, tmp_path):
    audit = AuditLog(tmp_path / "a.jsonl")
    # Use real-UTC clock so the policy engine's 24h window includes records
    # written by AuditLog (which stamps with datetime.now(UTC)). A frozen
    # clock in the past would exclude real-now audit entries.
    policy = PolicyEngine(cfg, audit, clock=lambda: datetime.now(UTC))
    from aite.core.simulator import Simulator
    sim = Simulator(mock_chain)
    return Signer(mock_ks, mock_chain, policy, sim, audit)


def _intent(to=ADDR_ALICE, amount=10**15, kind="eth", token=None):
    return TransferIntent(kind=kind, to=to, amount_base=amount, token=token, memo=None)


class TestPermitPath:
    def test_successful_eth_transfer(self, signer, mock_chain, mock_ks):
        rec = signer.execute(_intent(), turn_id="t1")
        assert rec.status == "submitted"
        assert rec.tx_hash.startswith("0x")
        assert mock_ks.sign_transaction.called
        assert mock_chain.send_raw.called


class TestRejectPath:
    def test_recipient_not_allowlisted(self, signer, mock_ks, mock_chain):
        rec = signer.execute(_intent(to=ADDR_EVIL), turn_id="t2")
        assert rec.status == "rejected"
        assert rec.policy.code == "RECIPIENT_NOT_ALLOWLISTED"
        mock_ks.sign_transaction.assert_not_called()
        mock_chain.send_raw.assert_not_called()


class TestConfirmationFlow:
    def test_large_amount_returns_pending(self, signer):
        rec = signer.execute(_intent(amount=5 * 10**17), turn_id="t3")
        assert rec.status == "pending_confirmation"
        assert rec.policy.confirmation_token is not None
        assert rec.policy.confirmation_expires_at is not None

    def test_resubmit_with_token_succeeds(self, signer, mock_chain):
        rec1 = signer.execute(_intent(amount=5 * 10**17), turn_id="t4")
        token = rec1.policy.confirmation_token
        rec2 = signer.execute(
            _intent(amount=5 * 10**17), turn_id="t4", confirmation_token=token
        )
        assert rec2.status == "submitted"

    def test_invalid_token_rejected(self, signer):
        signer.execute(_intent(amount=5 * 10**17), turn_id="t5")
        rec2 = signer.execute(
            _intent(amount=5 * 10**17), turn_id="t5", confirmation_token="wrong_token"
        )
        assert rec2.status == "rejected"
        assert rec2.policy.code == "CONFIRMATION_TOKEN_INVALID"

    def test_mismatched_intent_rejected(self, signer):
        rec1 = signer.execute(_intent(amount=5 * 10**17), turn_id="t6")
        token = rec1.policy.confirmation_token
        rec2 = signer.execute(
            _intent(amount=6 * 10**17), turn_id="t6", confirmation_token=token
        )
        assert rec2.policy.code == "CONFIRMATION_INTENT_MISMATCH"

    def test_already_used_token_rejected(self, signer):
        rec1 = signer.execute(_intent(amount=5 * 10**17), turn_id="t7")
        token = rec1.policy.confirmation_token
        signer.execute(
            _intent(amount=5 * 10**17), turn_id="t7", confirmation_token=token
        )
        # 第三次再用
        rec3 = signer.execute(
            _intent(amount=5 * 10**17), turn_id="t7", confirmation_token=token
        )
        assert rec3.policy.code == "CONFIRMATION_ALREADY_USED"

    def test_expired_token_rejected(self, signer, mock_chain, mock_ks, cfg, tmp_path):
        """Expiry path (§4.7.3): pending older than TTL → CONFIRMATION_EXPIRED and
        an `expired` audit entry is appended (cap released)."""
        from aite.core import signer as signer_mod

        rec1 = signer.execute(_intent(amount=5 * 10**17), turn_id="t_exp")
        token = rec1.policy.confirmation_token

        # Force expiry by temporarily shrinking TTL so the expiry check trips on
        # the next resubmit. We mutate the pending entry's `expires_at` by patching
        # what the signer sees via the audit history: rewrite jsonl's
        # confirmation_expires_at to one second ago.
        import json
        from datetime import timedelta

        audit_path = signer.audit.path
        lines = audit_path.read_text().splitlines()
        patched = []
        past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        for line in lines:
            obj = json.loads(line)
            if obj.get("status") == "pending_confirmation":
                obj["policy"]["confirmation_expires_at"] = past
            patched.append(json.dumps(obj, sort_keys=True, separators=(",", ":")))
        audit_path.write_text("\n".join(patched) + "\n")

        rec2 = signer.execute(
            _intent(amount=5 * 10**17), turn_id="t_exp", confirmation_token=token
        )
        assert rec2.status == "rejected"
        assert rec2.policy.code == "CONFIRMATION_EXPIRED"
        # an `expired` audit entry should have been appended
        entries = signer.audit.iter_by_turn("t_exp")
        assert any(r.status == "expired" for r in entries)
        # sentinel use to avoid lint for unused import
        assert signer_mod.CONFIRMATION_TTL_SECONDS == 300


class TestSimulationFailure:
    def test_sim_failure_writes_failed_status(self, signer, mock_chain, mock_ks):
        from aite.core.errors import ChainError
        mock_chain.eth_call.side_effect = ChainError("CALL_REVERTED", "revert: insufficient")
        mock_chain.estimate_gas.side_effect = ChainError("CALL_REVERTED", "revert")
        rec = signer.execute(_intent(), turn_id="t8")
        assert rec.status == "failed"
        mock_ks.sign_transaction.assert_not_called()


class TestPreview:
    def test_preview_does_not_touch_audit(self, signer, tmp_path):
        pv = signer.preview(_intent())
        assert pv.decision.code == "PERMIT"
        assert pv.sim is not None
        # 审计应为空
        content = (tmp_path / "a.jsonl").read_text()
        assert content.strip() == ""


class TestConcurrency:
    def test_parallel_executes_are_serialized(self, signer, mock_chain):
        results = []

        def worker(i):
            r = signer.execute(_intent(), turn_id=f"ct_{i}")
            results.append(r)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(results) == 10
        # 所有都 submitted
        assert all(r.status == "submitted" for r in results)
