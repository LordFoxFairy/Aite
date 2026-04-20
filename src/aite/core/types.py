from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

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
