from unittest.mock import MagicMock

import pytest
from eth_utils import to_checksum_address

from aite.agent.tools import TOOL_SCHEMAS, ToolDispatcher

ADDR_ALICE = to_checksum_address("0x" + "a" * 40)
ADDR_USDC = to_checksum_address("0x" + "c" * 40)


def test_tool_schemas_cover_required_tools():
    names = {s["name"] for s in TOOL_SCHEMAS}
    for expected in (
        "get_wallet_address",
        "get_eth_balance",
        "get_erc20_balance",
        "estimate_transfer",
        "send_eth",
        "send_erc20",
        "get_transaction",
        "list_recent_transactions",
    ):
        assert expected in names


def test_schema_has_input_json_schema():
    for s in TOOL_SCHEMAS:
        assert "name" in s
        assert "description" in s
        assert "input_schema" in s
        assert s["input_schema"]["type"] == "object"


@pytest.fixture
def deps():
    signer = MagicMock()
    chain = MagicMock()
    audit = MagicMock()
    return signer, chain, audit


def test_dispatch_get_wallet_address(deps):
    signer, chain, audit = deps
    signer.ks.address = ADDR_ALICE
    d = ToolDispatcher(signer, chain, audit)
    out = d.call("get_wallet_address", {})
    assert out == {"ok": True, "address": ADDR_ALICE}


def test_dispatch_get_eth_balance(deps):
    signer, chain, audit = deps
    chain.get_balance.return_value = 10**18
    signer.ks.address = ADDR_ALICE
    d = ToolDispatcher(signer, chain, audit)
    out = d.call("get_eth_balance", {})
    assert out["ok"] is True
    assert out["balance_wei"] == 10**18
    assert out["balance_eth"] == "1"


def test_send_eth_converts_decimal_to_wei(deps):
    signer, chain, audit = deps
    from datetime import UTC, datetime

    from aite.core.types import PolicyDecision, TransferIntent, TxRecord
    signer.ks.address = ADDR_ALICE
    rec = TxRecord(
        turn_id="t1",
        tx_hash="0x" + "ab" * 32,
        intent=TransferIntent(
            kind="eth", to=ADDR_ALICE, amount_base=10**15, token=None, memo=None
        ),
        sim=None,
        policy=PolicyDecision(
            allow=True,
            reason="ok",
            code="PERMIT",
            details={},
            requires_confirmation=False,
            confirmation_token=None,
            confirmation_expires_at=None,
        ),
        status="submitted",
        nonce=0,
        prompt_hash=None,
        timestamp=datetime.now(UTC),
        prev_hash="0" * 64,
        entry_hash="1" * 64,
    )
    signer.execute.return_value = rec
    d = ToolDispatcher(signer, chain, audit)
    d.call("send_eth", {"to": ADDR_ALICE, "amount_eth": "0.001"}, turn_id="t1")
    # signer.execute 被调用，amount_base 为 10**15 wei
    intent_passed = signer.execute.call_args.args[0]
    assert intent_passed.amount_base == 10**15


def test_error_from_signer_becomes_structured_result(deps):
    from aite.core.errors import ChainError
    signer, chain, audit = deps
    signer.ks.address = ADDR_ALICE
    signer.execute.side_effect = ChainError("BROADCAST_FAILED", "nope")
    d = ToolDispatcher(signer, chain, audit)
    out = d.call("send_eth", {"to": ADDR_ALICE, "amount_eth": "0.001"}, turn_id="t1")
    assert out == {"ok": False, "code": "BROADCAST_FAILED", "message": "nope", "details": {}}
