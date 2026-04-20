from unittest.mock import MagicMock

from eth_utils import to_checksum_address

from aite.core.errors import ChainError
from aite.core.simulator import Simulator, decode_revert_reason
from aite.core.types import TransferIntent

ADDR_A = to_checksum_address("0x" + "a" * 40)
ADDR_B = to_checksum_address("0x" + "b" * 40)
ADDR_USDC = to_checksum_address("0x" + "c" * 40)


class TestRevertDecode:
    def test_decodes_error_string(self):
        # selector Error(string) = 0x08c379a0; offset=0x20; len=5; "hello"
        raw = bytes.fromhex(
            "08c379a0"
            + "0" * 62 + "20"   # offset = 32
            + "0" * 62 + "05"   # len = 5
            + "68656c6c6f" + "0" * 54  # "hello" padded
        )
        assert decode_revert_reason(raw) == "hello"

    def test_fallback_to_raw_hex(self):
        raw = bytes.fromhex("deadbeef")
        r = decode_revert_reason(raw)
        assert r is not None
        assert "deadbeef" in r


class TestSimulator:
    def test_eth_transfer_ok(self):
        chain = MagicMock()
        chain.estimate_gas.return_value = 21000
        chain.suggest_fees.return_value = (30 * 10**9, 2 * 10**9)
        chain.get_balance.return_value = 10**18
        chain.eth_call.return_value = b""
        sim = Simulator(chain)
        intent = TransferIntent(kind="eth", to=ADDR_A, amount_base=10**15, token=None, memo=None)
        r = sim.simulate(intent, tx={"to": ADDR_A, "value": 10**15}, from_=ADDR_B)
        assert r.ok is True
        assert r.gas_estimate == 21000
        assert r.fee_wei == 21000 * 30 * 10**9
        assert r.balance_after_base == 10**18 - 10**15 - 21000 * 30 * 10**9

    def test_revert_marks_ok_false(self):
        chain = MagicMock()
        chain.eth_call.side_effect = ChainError("CALL_REVERTED", "revert: nope")
        chain.estimate_gas.side_effect = ChainError("CALL_REVERTED", "revert")
        sim = Simulator(chain)
        intent = TransferIntent(kind="eth", to=ADDR_A, amount_base=10**15, token=None, memo=None)
        r = sim.simulate(intent, tx={}, from_=ADDR_B)
        assert r.ok is False
        assert r.revert_reason is not None

    def test_erc20_balance_is_token_balance(self):
        chain = MagicMock()
        chain.estimate_gas.return_value = 55000
        chain.suggest_fees.return_value = (30 * 10**9, 2 * 10**9)
        chain.get_balance.return_value = 10**18
        chain.get_erc20_balance.return_value = 100_000_000  # 100 USDC (6 decimals)
        chain.eth_call.return_value = b""
        sim = Simulator(chain)
        intent = TransferIntent(
            kind="erc20", to=ADDR_A, amount_base=10_000_000, token=ADDR_USDC, memo=None
        )
        r = sim.simulate(intent, tx={"to": ADDR_USDC}, from_=ADDR_B)
        assert r.balance_before_base == 100_000_000
        assert r.balance_after_base == 90_000_000
        assert r.eth_balance_after_wei == 10**18 - 55000 * 30 * 10**9
