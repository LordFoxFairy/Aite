from __future__ import annotations

from typing import Any


class AiteError(Exception):
    """Base exception for all Aite errors."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"[{code}] {message}")


class WalletError(AiteError):
    """Keystore / encryption failures."""


class ChainError(AiteError):
    """RPC / broadcast failures."""


class PolicyError(AiteError):
    """Internal policy engine bugs (normal reject is NOT an exception)."""


class SimulatorError(AiteError):
    """Simulation failures."""


class AuditError(AiteError):
    """Audit log corruption / lock failures."""
