from datetime import datetime, timezone

import pytest
from eth_utils import to_checksum_address

from aite.core.types import (
    PolicyConfig,
    PolicyDecision,
    SimResult,
    TransferIntent,
)


ADDR_AGENT = to_checksum_address("0x" + "1" * 40)
ADDR_ALICE = to_checksum_address("0x" + "a" * 40)
ADDR_BOB = to_checksum_address("0x" + "b" * 40)
ADDR_USDC = to_checksum_address("0x" + "c" * 40)


@pytest.fixture
def intent_eth_small():
    return TransferIntent(
        kind="eth", to=ADDR_ALICE, amount_base=10**15, token=None, memo="test"
    )


@pytest.fixture
def intent_eth_large():
    return TransferIntent(
        kind="eth", to=ADDR_ALICE, amount_base=5 * 10**17, token=None, memo=None
    )


@pytest.fixture
def intent_erc20_small():
    return TransferIntent(
        kind="erc20", to=ADDR_ALICE, amount_base=10_000_000, token=ADDR_USDC, memo=None
    )


@pytest.fixture
def permit_decision():
    return PolicyDecision(
        allow=True, reason="ok", code="PERMIT", details={},
        requires_confirmation=False,
        confirmation_token=None, confirmation_expires_at=None,
    )


@pytest.fixture
def permissive_policy_config():
    return PolicyConfig(
        per_tx_cap_wei=10**18,
        daily_cap_wei=10**19,
        erc20_per_tx_cap={ADDR_USDC: 10**12},
        erc20_daily_cap={ADDR_USDC: 10**13},
        recipient_allowlist={ADDR_ALICE, ADDR_BOB},
        token_allowlist={ADDR_USDC},
        rate_limit_per_minute=60,
        require_confirmation_above_wei=10**17,
    )


@pytest.fixture
def frozen_now():
    """统一时钟基准，测试中注入 PolicyEngine。"""
    return datetime(2026, 4, 20, 12, 0, 0, tzinfo=timezone.utc)
