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
