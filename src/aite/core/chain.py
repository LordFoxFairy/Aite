from __future__ import annotations

import logging
from typing import Any

from eth_typing import ChecksumAddress
from web3 import Web3
from web3.types import TxReceipt

from aite.core.errors import ChainError

logger = logging.getLogger(__name__)


# 最小 ERC-20 ABI：只要 transfer / balanceOf / decimals / symbol
_ERC20_ABI = [
    {"constant": False, "inputs": [{"name": "to", "type": "address"},
                                    {"name": "amount", "type": "uint256"}],
     "name": "transfer", "outputs": [{"type": "bool"}],
     "stateMutability": "nonpayable", "type": "function"},
    {"constant": True, "inputs": [{"name": "owner", "type": "address"}],
     "name": "balanceOf", "outputs": [{"type": "uint256"}],
     "stateMutability": "view", "type": "function"},
    {"constant": True, "inputs": [], "name": "decimals",
     "outputs": [{"type": "uint8"}], "stateMutability": "view", "type": "function"},
    {"constant": True, "inputs": [], "name": "symbol",
     "outputs": [{"type": "string"}], "stateMutability": "view", "type": "function"},
]


class ChainClient:
    def __init__(self, rpc_url: str, chain_id: int = 11155111) -> None:
        self._w3 = Web3(Web3.HTTPProvider(rpc_url))
        if not self._w3.is_connected():
            # Intentionally do NOT log rpc_url (may contain API keys).
            logger.error("RPC connect failed", extra={"chain_id": chain_id})
            raise ChainError("RPC_CONNECT_FAILED", f"cannot connect to {rpc_url}")
        self.chain_id = chain_id
        logger.info("RPC connected", extra={"chain_id": chain_id})

    def get_balance(self, address: ChecksumAddress) -> int:
        return self._w3.eth.get_balance(address)

    def get_erc20_balance(self, token: ChecksumAddress, owner: ChecksumAddress) -> int:
        c = self._w3.eth.contract(address=token, abi=_ERC20_ABI)
        return c.functions.balanceOf(owner).call()

    def get_erc20_decimals(self, token: ChecksumAddress) -> int:
        c = self._w3.eth.contract(address=token, abi=_ERC20_ABI)
        return c.functions.decimals().call()

    def get_erc20_symbol(self, token: ChecksumAddress) -> str:
        c = self._w3.eth.contract(address=token, abi=_ERC20_ABI)
        return c.functions.symbol().call()

    def build_eth_transfer(
        self, to: ChecksumAddress, amount_base: int, from_: ChecksumAddress
    ) -> dict[str, Any]:
        return {
            "from": from_,
            "to": to,
            "value": amount_base,
            "chainId": self.chain_id,
            "type": 2,
            "gas": 21000,  # 纯转账固定值；ERC-20 走 estimate
        }

    def build_erc20_transfer(
        self, token: ChecksumAddress, to: ChecksumAddress,
        amount_base: int, from_: ChecksumAddress,
    ) -> dict[str, Any]:
        c = self._w3.eth.contract(address=token, abi=_ERC20_ABI)
        tx = c.functions.transfer(to, amount_base).build_transaction({
            "from": from_, "chainId": self.chain_id, "type": 2,
        })
        # 移除 web3 自填的 nonce/gas/fee（Signer 补）
        for k in ("nonce", "maxFeePerGas", "maxPriorityFeePerGas"):
            tx.pop(k, None)
        return tx

    def estimate_gas(self, tx: dict) -> int:
        return self._w3.eth.estimate_gas(tx)

    def suggest_fees(self) -> tuple[int, int]:
        tip = self._w3.eth.max_priority_fee
        base = self._w3.eth.gas_price
        return (base + tip, tip)

    def get_nonce(self, addr: ChecksumAddress, pending: bool = True) -> int:
        block_id = "pending" if pending else "latest"
        n = self._w3.eth.get_transaction_count(addr, block_id)
        logger.info(
            "Fetched nonce",
            extra={"address": addr, "block": block_id, "nonce": n},
        )
        return n

    def send_raw(self, raw: bytes) -> str:
        # 广播签名后的 raw tx；永远不 log raw 字节本身
        try:
            h = self._w3.eth.send_raw_transaction(raw)
            # web3.py v7 返回 HexBytes（bytes 子类），其 .hex() 在 hexbytes>=1.0 下已含 "0x" 前缀
            # 纯 bytes 的 .hex() 不含前缀。这里做幂等规范化，避免 "0x0x..." 重复前缀
            raw_hex = h.hex() if isinstance(h, (bytes, bytearray)) else str(h)
            tx_hash = raw_hex if raw_hex.startswith("0x") else "0x" + raw_hex
            logger.info("Broadcast tx", extra={"tx_hash": tx_hash})
            return tx_hash
        except Exception as e:
            logger.error("Broadcast failed", extra={"error": str(e)})
            raise ChainError("BROADCAST_FAILED", str(e)) from e

    def wait_receipt(self, tx_hash: str, timeout: int = 120) -> TxReceipt | None:
        if timeout == 0:
            try:
                return self._w3.eth.get_transaction_receipt(tx_hash)
            except Exception:
                return None
        try:
            return self._w3.eth.wait_for_transaction_receipt(tx_hash, timeout=timeout)
        except Exception as e:
            raise ChainError("RECEIPT_TIMEOUT", str(e)) from e

    def eth_call(self, tx: dict) -> bytes:
        """用于 simulator 探测 revert。"""
        try:
            result = self._w3.eth.call(tx)
            logger.debug("eth_call ok", extra={"to": tx.get("to")})
            return result
        except Exception as e:
            # 让调用方处理；抛出同原因 ChainError
            logger.info("eth_call reverted", extra={"to": tx.get("to"), "error": str(e)})
            raise ChainError("CALL_REVERTED", str(e)) from e
