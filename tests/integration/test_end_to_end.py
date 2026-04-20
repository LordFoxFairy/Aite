"""集成测试：用 eth-tester 内存链走完整 Signer flow。

覆盖 4 个独立场景：
  A - 成功小额 ETH 转账 → submitted
  B - 大额 ETH 转账 → pending_confirmation → 带 token 重提 → submitted
  C - 非白名单收款方 → rejected，send_raw 从未被调用
  D - 审计链完整性：verify_chain True，篡改后返回 False
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from eth_tester import EthereumTester
from eth_utils import to_checksum_address
from web3 import Web3
from web3.providers.eth_tester import EthereumTesterProvider

from aite.core.audit import AuditLog
from aite.core.chain import ChainClient
from aite.core.policy import PolicyEngine
from aite.core.signer import Signer
from aite.core.simulator import Simulator
from aite.core.types import PolicyConfig, TransferIntent
from aite.core.wallet import Keystore

# --------------------------------------------------------------------------- #
# Fixtures                                                                    #
# --------------------------------------------------------------------------- #


def _make_in_memory_chain_client() -> tuple[ChainClient, EthereumTester, list[str], str]:
    """构造内存链 + ChainClient + 返回 (client, tester, accounts, first_pk_hex).

    绕过 ChainClient.__init__ 里的 HTTPProvider 连接检查，改用 EthereumTesterProvider。
    """
    tester = EthereumTester()
    w3 = Web3(EthereumTesterProvider(tester))
    assert w3.is_connected()

    # 用 __new__ 跳过 __init__ 里的 HTTP connect 检查
    client = ChainClient.__new__(ChainClient)
    client._w3 = w3
    client.chain_id = w3.eth.chain_id  # eth-tester 使用自己的 chain_id

    accounts = list(tester.get_accounts())
    # eth-tester backend 暴露确定性私钥列表
    first_pk_hex = tester.backend.account_keys[0].to_hex()
    return client, tester, accounts, first_pk_hex


@pytest.fixture
def chain_env():
    """每个测试独立一条内存链，互不污染。"""
    return _make_in_memory_chain_client()


@pytest.fixture
def keystore(chain_env, tmp_path: Path) -> Keystore:
    """用内存链上第一个测试账户的私钥导入 Keystore。"""
    _, _, _accs, pk_hex = chain_env
    ks_path = tmp_path / "keystore.json"
    return Keystore.import_pk(ks_path, password="integration-pw", private_key=pk_hex)


@pytest.fixture
def audit(tmp_path: Path) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl")


def _make_signer(
    chain: ChainClient,
    keystore: Keystore,
    audit: AuditLog,
    recipient_allowlist: set,
    per_tx_cap_wei: int = 10**18,
    daily_cap_wei: int = 10**19,
    require_confirmation_above_wei: int = 10**17,
) -> Signer:
    """组装一套完整的 Signer（真链 + 真 policy + 真 simulator + 真 audit）。"""
    cfg = PolicyConfig(
        per_tx_cap_wei=per_tx_cap_wei,
        daily_cap_wei=daily_cap_wei,
        erc20_per_tx_cap={},
        erc20_daily_cap={},
        recipient_allowlist=recipient_allowlist,
        token_allowlist=set(),
        rate_limit_per_minute=100,
        require_confirmation_above_wei=require_confirmation_above_wei,
    )
    policy = PolicyEngine(cfg, audit)
    sim = Simulator(chain)
    return Signer(keystore, chain, policy, sim, audit)


# --------------------------------------------------------------------------- #
# Scenario A - 成功小额 ETH 转账                                              #
# --------------------------------------------------------------------------- #


def test_scenario_a_small_eth_transfer_submitted(chain_env, keystore, audit):
    """小额 ETH 转账：策略通过 + 模拟通过 + 签名广播，最终 submitted。"""
    chain, _tester, accounts, _pk = chain_env
    recipient = to_checksum_address(accounts[1])

    signer = _make_signer(
        chain, keystore, audit,
        recipient_allowlist={recipient},
    )

    intent = TransferIntent(
        kind="eth",
        to=recipient,
        amount_base=10**15,  # 0.001 ETH，远低于阈值
        token=None,
        memo="scenario A",
    )

    record = signer.execute(intent, turn_id="scn-a")

    assert record.status == "submitted", f"期望 submitted，实际 {record.status}"
    assert record.tx_hash is not None, "submitted 记录必须带 tx_hash"
    assert record.tx_hash.startswith("0x"), f"tx_hash 必须以 0x 开头，实际 {record.tx_hash}"
    assert record.nonce == 0, f"首笔 nonce 应为 0，实际 {record.nonce}"

    # audit 里恰好一条 submitted
    history = audit.iter_by_turn("scn-a")
    assert len(history) == 1
    assert history[0].status == "submitted"

    print("[integration] scenario A small ETH transfer -> submitted OK")


# --------------------------------------------------------------------------- #
# Scenario B - 大额需确认 → 重提成功                                          #
# --------------------------------------------------------------------------- #


def test_scenario_b_large_transfer_pending_then_resubmit(chain_env, keystore, audit):
    """大额 ETH：第一次 pending_confirmation；带 token 重提后 submitted。"""
    chain, _tester, accounts, _pk = chain_env
    recipient = to_checksum_address(accounts[1])

    signer = _make_signer(
        chain, keystore, audit,
        recipient_allowlist={recipient},
        per_tx_cap_wei=10**18,
        require_confirmation_above_wei=10**17,
    )

    intent = TransferIntent(
        kind="eth",
        to=recipient,
        amount_base=5 * 10**17,  # 0.5 ETH，高于 0.1 ETH 确认阈值
        token=None,
        memo="scenario B",
    )

    # 第一次：触发 pending
    rec1 = signer.execute(intent, turn_id="scn-b")
    assert rec1.status == "pending_confirmation", (
        f"期望 pending_confirmation，实际 {rec1.status}"
    )
    raw_token = rec1.policy.confirmation_token
    assert raw_token, "pending 记录必须返回 raw confirmation_token"
    assert rec1.policy.confirmation_expires_at is not None

    # 第二次：带 raw token 重提（turn_id 相同）
    rec2 = signer.execute(intent, turn_id="scn-b", confirmation_token=raw_token)
    assert rec2.status == "submitted", f"期望 submitted，实际 {rec2.status}"
    assert rec2.tx_hash and rec2.tx_hash.startswith("0x")

    # audit 应当有 3 条：pending_confirmation / token_consumed / submitted
    history = audit.iter_by_turn("scn-b")
    statuses = [r.status for r in history]
    assert statuses == ["pending_confirmation", "token_consumed", "submitted"], (
        f"审计序列不对: {statuses}"
    )

    print("[integration] scenario B pending -> resubmit -> submitted OK")


# --------------------------------------------------------------------------- #
# Scenario C - 白名单外 → 拒绝                                                #
# --------------------------------------------------------------------------- #


def test_scenario_c_non_allowlisted_recipient_rejected(chain_env, keystore, audit, mocker):
    """收款方不在白名单：policy 直接拒绝，链层 send_raw 从未调用。"""
    chain, _tester, accounts, _pk = chain_env
    # 白名单里只放 accounts[1]，intent 打到 accounts[2]
    allowlisted = to_checksum_address(accounts[1])
    evil = to_checksum_address(accounts[2])

    signer = _make_signer(
        chain, keystore, audit,
        recipient_allowlist={allowlisted},
    )

    # spy chain.send_raw 以确认从未被调用
    send_raw_spy = mocker.spy(chain, "send_raw")

    intent = TransferIntent(
        kind="eth",
        to=evil,
        amount_base=10**15,
        token=None,
        memo="scenario C",
    )

    record = signer.execute(intent, turn_id="scn-c")

    assert record.status == "rejected", f"期望 rejected，实际 {record.status}"
    assert record.policy.code == "RECIPIENT_NOT_ALLOWLISTED", (
        f"期望 RECIPIENT_NOT_ALLOWLISTED，实际 {record.policy.code}"
    )
    assert record.tx_hash is None
    send_raw_spy.assert_not_called()

    print("[integration] scenario C non-allowlisted -> rejected OK")


# --------------------------------------------------------------------------- #
# Scenario D - 审计链完整性                                                    #
# --------------------------------------------------------------------------- #


def test_scenario_d_audit_chain_integrity(chain_env, keystore, audit):
    """跑完 A+B+C 全场景 → verify_chain True；篡改一行后 → False。"""
    chain, _tester, accounts, _pk = chain_env
    addr_b = to_checksum_address(accounts[1])
    addr_c = to_checksum_address(accounts[2])

    signer = _make_signer(
        chain, keystore, audit,
        recipient_allowlist={addr_b},  # C 场景打到 addr_c 不在白名单 → rejected
        require_confirmation_above_wei=10**17,
    )

    # --- A: 小额成功 ---
    signer.execute(
        TransferIntent(kind="eth", to=addr_b, amount_base=10**15, token=None, memo=None),
        turn_id="scn-d-a",
    )

    # --- B: 大额 pending + 重提 ---
    rec_b1 = signer.execute(
        TransferIntent(kind="eth", to=addr_b, amount_base=5 * 10**17, token=None, memo=None),
        turn_id="scn-d-b",
    )
    assert rec_b1.status == "pending_confirmation"
    signer.execute(
        TransferIntent(kind="eth", to=addr_b, amount_base=5 * 10**17, token=None, memo=None),
        turn_id="scn-d-b",
        confirmation_token=rec_b1.policy.confirmation_token,
    )

    # --- C: 非白名单 rejected ---
    signer.execute(
        TransferIntent(kind="eth", to=addr_c, amount_base=10**15, token=None, memo=None),
        turn_id="scn-d-c",
    )

    # 1) 完整链应 verify 通过
    assert audit.verify_chain() is True, "完整审计链 verify 应当为 True"

    # 2) 手动篡改第一行的某字段（修改 amount_base）
    lines = audit.path.read_text().splitlines()
    assert lines, "audit log 不应为空"
    first_obj = json.loads(lines[0])
    original_amount = first_obj["intent"]["amount_base"]
    first_obj["intent"]["amount_base"] = original_amount + 1  # 篡改 1 wei
    # 保持 sort_keys + 紧凑分隔符，确保和审计写入风格一致（即使不一致也不影响 verify）
    lines[0] = json.dumps(first_obj, sort_keys=True, separators=(",", ":"))
    audit.path.write_text("\n".join(lines) + "\n")

    # 3) 篡改后 verify_chain 必须返回 False
    assert audit.verify_chain() is False, "篡改后的链 verify 应当为 False"

    print("[integration] scenario D audit chain verify + tamper detection OK")
