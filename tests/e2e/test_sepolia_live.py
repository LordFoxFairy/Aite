"""Sepolia 测试网真连通性 smoke test（默认 skip，手动触发）。

运行：pytest -m slow tests/e2e/ 并设置 AITE_TEST_PRIVATE_KEY。
若环境变量缺失，跳过。
"""
import os

import pytest

from aite.core.chain import ChainClient
from aite.core.wallet import Keystore


@pytest.mark.slow
def test_sepolia_balance_query(tmp_path):
    """连通 Sepolia RPC 并查询某测试账户余额，断言 ≥ 0。"""
    rpc = os.environ.get("AITE_RPC_URL", "https://ethereum-sepolia-rpc.publicnode.com")
    pk = os.environ.get("AITE_TEST_PRIVATE_KEY")
    if not pk:
        pytest.skip("AITE_TEST_PRIVATE_KEY not set")
    ks = Keystore.import_pk(tmp_path / "ks.json", password="t", private_key=pk)
    c = ChainClient(rpc, chain_id=11155111)
    bal = c.get_balance(ks.address)
    assert bal >= 0


@pytest.mark.slow
def test_sepolia_rpc_connects():
    """只测 RPC 连通性，不需要私钥。"""
    rpc = os.environ.get("AITE_RPC_URL", "https://ethereum-sepolia-rpc.publicnode.com")
    c = ChainClient(rpc, chain_id=11155111)
    # 能拿到 gas price 证明连通
    mx, tip = c.suggest_fees()
    assert mx > 0
    assert tip >= 0
