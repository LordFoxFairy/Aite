from unittest.mock import MagicMock, patch

import pytest

from aite.core.chain import ChainClient
from aite.core.errors import ChainError


@pytest.fixture
def mock_w3():
    with patch("aite.core.chain.Web3") as w3_cls:
        w3 = MagicMock()
        w3.is_connected.return_value = True
        w3_cls.HTTPProvider = MagicMock()
        w3_cls.return_value = w3
        yield w3


class TestChainClient:
    def test_connect_ok(self, mock_w3):
        c = ChainClient("http://rpc", chain_id=11155111)
        assert c.chain_id == 11155111

    def test_connect_fails(self, mock_w3):
        mock_w3.is_connected.return_value = False
        with pytest.raises(ChainError) as exc:
            ChainClient("http://rpc")
        assert exc.value.code == "RPC_CONNECT_FAILED"

    def test_get_balance(self, mock_w3):
        mock_w3.eth.get_balance.return_value = 10**18
        c = ChainClient("http://rpc")
        assert c.get_balance("0x" + "a" * 40) == 10**18

    def test_get_nonce_pending(self, mock_w3):
        mock_w3.eth.get_transaction_count.return_value = 42
        c = ChainClient("http://rpc")
        n = c.get_nonce("0x" + "a" * 40, pending=True)
        assert n == 42
        mock_w3.eth.get_transaction_count.assert_called_with("0x" + "a" * 40, "pending")

    def test_build_eth_transfer_returns_dict(self, mock_w3):
        c = ChainClient("http://rpc", chain_id=11155111)
        tx = c.build_eth_transfer(
            to="0x" + "a" * 40, amount_base=10**15, from_="0x" + "b" * 40
        )
        assert tx["to"] == "0x" + "a" * 40
        assert tx["value"] == 10**15
        assert tx["chainId"] == 11155111
        assert tx["type"] == 2
        assert "nonce" not in tx   # Signer 会补
        assert "maxFeePerGas" not in tx  # Signer 会补

    def test_suggest_fees_returns_tuple(self, mock_w3):
        mock_w3.eth.gas_price = 20 * 10**9
        mock_w3.eth.max_priority_fee = 2 * 10**9
        c = ChainClient("http://rpc")
        mx, tip = c.suggest_fees()
        assert mx > 0 and tip > 0
        assert mx >= tip

    def test_send_raw(self, mock_w3):
        mock_w3.eth.send_raw_transaction.return_value = bytes.fromhex("ab" * 32)
        c = ChainClient("http://rpc")
        h = c.send_raw(b"rawdata")
        assert h.startswith("0x")
        assert len(h) == 66

    def test_send_raw_hexbytes_no_double_prefix(self, mock_w3):
        # web3.py v7 实际返回 HexBytes，其 .hex() 已含 "0x"；不应出现 "0x0x..."
        from hexbytes import HexBytes
        mock_w3.eth.send_raw_transaction.return_value = HexBytes("0x" + "ab" * 32)
        c = ChainClient("http://rpc")
        h = c.send_raw(b"rawdata")
        assert h.startswith("0x")
        assert not h.startswith("0x0x")
        assert len(h) == 66

    def test_send_raw_error_wraps(self, mock_w3):
        mock_w3.eth.send_raw_transaction.side_effect = RuntimeError("nonce too low")
        c = ChainClient("http://rpc")
        with pytest.raises(ChainError) as exc:
            c.send_raw(b"rawdata")
        assert exc.value.code == "BROADCAST_FAILED"

    def test_wait_receipt_timeout_zero_returns_none_when_pending(self, mock_w3):
        mock_w3.eth.get_transaction_receipt.side_effect = Exception("not found")
        c = ChainClient("http://rpc")
        r = c.wait_receipt("0x" + "a" * 64, timeout=0)
        assert r is None

    def test_wait_receipt_blocking_success(self, mock_w3):
        receipt = {"status": 1, "transactionHash": bytes.fromhex("ab" * 32)}
        mock_w3.eth.wait_for_transaction_receipt.return_value = receipt
        c = ChainClient("http://rpc")
        r = c.wait_receipt("0x" + "a" * 64, timeout=30)
        assert r is receipt

    def test_build_erc20_transfer(self, mock_w3):
        # mock contract
        contract = MagicMock()
        contract.functions.transfer.return_value.build_transaction.return_value = {
            "to": "0x" + "c" * 40,
            "value": 0,
            "data": "0xa9059cbb...",
            "chainId": 11155111,
            "type": 2,
        }
        mock_w3.eth.contract.return_value = contract
        c = ChainClient("http://rpc", chain_id=11155111)
        tx = c.build_erc20_transfer(
            token="0x" + "c" * 40, to="0x" + "a" * 40, amount_base=10**6,
            from_="0x" + "b" * 40,
        )
        assert tx["data"].startswith("0xa9059cbb")
        assert tx["value"] == 0
