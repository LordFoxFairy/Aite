import pytest
from aite.core.errors import (
    AiteError,
    WalletError,
    ChainError,
    PolicyError,
    SimulatorError,
    AuditError,
)


def test_all_errors_inherit_from_aite_error():
    for klass in (WalletError, ChainError, PolicyError, SimulatorError, AuditError):
        assert issubclass(klass, AiteError)
        assert issubclass(klass, Exception)


def test_error_carries_code_and_message():
    err = ChainError("RPC_FAILED", "rpc boom")
    assert err.code == "RPC_FAILED"
    assert err.message == "rpc boom"
    assert "RPC_FAILED" in str(err)
    assert "rpc boom" in str(err)


def test_error_optional_details_dict():
    err = PolicyError("DAILY_CAP_EXCEEDED", "超额", details={"used": 1, "cap": 2})
    assert err.details == {"used": 1, "cap": 2}


def test_error_default_details_is_empty_dict():
    err = WalletError("BAD_PASSWORD", "wrong")
    assert err.details == {}
