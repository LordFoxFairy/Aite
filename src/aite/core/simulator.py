from __future__ import annotations

import logging

from aite.core.chain import ChainClient
from aite.core.errors import ChainError
from aite.core.types import SimResult, TransferIntent

logger = logging.getLogger(__name__)


_ERROR_STRING_SELECTOR = bytes.fromhex("08c379a0")


def decode_revert_reason(data: bytes | None) -> str | None:
    if not data:
        return None
    if data.startswith(_ERROR_STRING_SELECTOR) and len(data) >= 4 + 64:
        try:
            # skip selector (4) + offset (32)
            length = int.from_bytes(data[4 + 32:4 + 64], "big")
            raw = data[4 + 64:4 + 64 + length]
            return raw.decode("utf-8", errors="replace")
        except Exception:
            pass
    return "0x" + data.hex()


class Simulator:
    def __init__(self, chain: ChainClient) -> None:
        self.chain = chain

    def simulate(self, intent: TransferIntent, tx: dict, from_) -> SimResult:
        logger.info(
            "simulate entry",
            extra={"kind": intent.kind, "from": from_},
        )

        # 1. eth_call 探测 revert
        try:
            call_tx = {**tx, "from": from_}
            self.chain.eth_call(call_tx)
        except ChainError as e:
            logger.info("simulate revert", extra={"reason": e.message})
            return self._failed_result(intent, from_, reason=e.message)

        # 2. estimate_gas
        try:
            gas = self.chain.estimate_gas({**tx, "from": from_})
        except ChainError as e:
            logger.info("simulate revert", extra={"reason": e.message})
            return self._failed_result(intent, from_, reason=e.message)

        # 3. fees
        max_fee, _ = self.chain.suggest_fees()
        fee_wei = gas * max_fee

        # 4. 余额前后
        eth_balance = self.chain.get_balance(from_)
        eth_balance_after = eth_balance - fee_wei
        if intent.kind == "eth":
            balance_before = eth_balance
            balance_after = eth_balance - intent.amount_base - fee_wei
            eth_after = balance_after
        else:
            balance_before = self.chain.get_erc20_balance(intent.token, from_)
            balance_after = balance_before - intent.amount_base
            eth_after = eth_balance_after

        logger.info(
            "simulate ok",
            extra={"gas_estimate": gas, "fee_wei": fee_wei},
        )
        return SimResult(
            ok=True, gas_estimate=gas, fee_wei=fee_wei,
            balance_before_base=balance_before,
            balance_after_base=balance_after,
            eth_balance_after_wei=eth_after,
            revert_reason=None,
        )

    def _failed_result(self, intent: TransferIntent, from_, reason: str) -> SimResult:
        try:
            eth_balance = self.chain.get_balance(from_)
        except Exception:
            eth_balance = 0
        return SimResult(
            ok=False, gas_estimate=0, fee_wei=0,
            balance_before_base=eth_balance,
            balance_after_base=eth_balance,
            eth_balance_after_wei=eth_balance,
            revert_reason=reason,
        )
