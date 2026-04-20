"""Tool schemas 与 ToolDispatcher。

本模块位于 application 层，充当 adapter：把来自 LLM 的 tool calls
翻译为 domain intents（TransferIntent 等），并调用 core 层的
Signer / ChainClient / AuditLog 执行查询或动作。

设计要点：
- TOOL_SCHEMAS：按 Anthropic tool-use 的格式声明可调用工具（name +
  description + input_schema）。description 复用 agent.prompts.TOOL_DESCRIPTIONS。
- ToolDispatcher.call：单一入口，按 name 路由到 `_tool_<name>` 方法。
  任何 AiteError 都会被转为 `{"ok": False, "code": ..., "message": ..., "details": ...}`
  的结构化结果返回，LLM 可据此继续对话。
- 日志约束：每次 tool call 前后记录 name / turn_id / 结果 code，地址仅
  记 `addr[:6]...addr[-4:]`，不记 memo 细节，不记 raw token。
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import asdict
from decimal import Decimal
from typing import Any

from eth_utils import to_checksum_address

from aite.agent.prompts import TOOL_DESCRIPTIONS
from aite.core.audit import AuditLog
from aite.core.chain import ChainClient
from aite.core.errors import AiteError
from aite.core.signer import Signer
from aite.core.types import TransferIntent

logger = logging.getLogger(__name__)


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_wallet_address",
        "description": TOOL_DESCRIPTIONS["get_wallet_address"],
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_eth_balance",
        "description": TOOL_DESCRIPTIONS["get_eth_balance"],
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_erc20_balance",
        "description": TOOL_DESCRIPTIONS["get_erc20_balance"],
        "input_schema": {
            "type": "object",
            "properties": {"token_address": {"type": "string"}},
            "required": ["token_address"],
        },
    },
    {
        "name": "estimate_transfer",
        "description": TOOL_DESCRIPTIONS["estimate_transfer"],
        "input_schema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["eth", "erc20"]},
                "to": {"type": "string"},
                "amount_eth": {"type": "string"},
                "amount_token": {"type": "string"},
                "token": {"type": "string"},
                "memo": {"type": "string"},
            },
            "required": ["kind", "to"],
        },
    },
    {
        "name": "send_eth",
        "description": TOOL_DESCRIPTIONS["send_eth"],
        "input_schema": {
            "type": "object",
            "properties": {
                "to": {"type": "string"},
                "amount_eth": {"type": "string"},
                "memo": {"type": "string"},
                "confirmation_token": {"type": "string"},
            },
            "required": ["to", "amount_eth"],
        },
    },
    {
        "name": "send_erc20",
        "description": TOOL_DESCRIPTIONS["send_erc20"],
        "input_schema": {
            "type": "object",
            "properties": {
                "token": {"type": "string"},
                "to": {"type": "string"},
                "amount_token": {"type": "string"},
                "memo": {"type": "string"},
                "confirmation_token": {"type": "string"},
            },
            "required": ["token", "to", "amount_token"],
        },
    },
    {
        "name": "get_transaction",
        "description": TOOL_DESCRIPTIONS["get_transaction"],
        "input_schema": {
            "type": "object",
            "properties": {"tx_hash": {"type": "string"}},
            "required": ["tx_hash"],
        },
    },
    {
        "name": "list_recent_transactions",
        "description": TOOL_DESCRIPTIONS["list_recent_transactions"],
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer"},
                "since_hours": {"type": "integer"},
            },
        },
    },
]


def _eth_to_wei(s: str) -> int:
    # 人类可读 ETH 字符串转 wei 整数
    return int(Decimal(s) * (10**18))


def _token_to_base(s: str, decimals: int) -> int:
    # 人类可读 token 字符串按 decimals 转最小单位
    return int(Decimal(s) * (10**decimals))


def _redact_address(addr: str | None) -> str:
    # 日志脱敏：保留地址首 6 与末 4 字符
    if not addr:
        return "<none>"
    if len(addr) <= 10:
        return addr
    return f"{addr[:6]}...{addr[-4:]}"


def _token_fingerprint(raw_token: str | None) -> str:
    # confirmation_token 脱敏：sha256(token)[:8]
    if not raw_token:
        return "<none>"
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()[:8]


def _serialize_record(rec) -> dict:
    """Tool 可见版：strip prev_hash / entry_hash / prompt_hash / turn_id。"""
    return {
        "status": rec.status,
        "tx_hash": rec.tx_hash,
        "nonce": rec.nonce,
        "intent": {
            "kind": rec.intent.kind,
            "to": rec.intent.to,
            "amount_base": rec.intent.amount_base,
            "token": rec.intent.token,
        },
        "sim": (None if rec.sim is None else asdict(rec.sim)),
        "policy": {
            "allow": rec.policy.allow,
            "code": rec.policy.code,
            "reason": rec.policy.reason,
            "details": rec.policy.details,
            "requires_confirmation": rec.policy.requires_confirmation,
            # raw token 给 agent；审计层另存 sha256
            "confirmation_token": rec.policy.confirmation_token,
            "confirmation_expires_at": (
                rec.policy.confirmation_expires_at.isoformat()
                if rec.policy.confirmation_expires_at
                else None
            ),
        },
        "timestamp": rec.timestamp.isoformat(),
    }


class ToolDispatcher:
    """Application-layer adapter：将 LLM tool calls 翻译为 domain intents。

    负责：
    - 参数反序列化（人类可读金额 -> wei / base unit、地址 checksum 化）
    - 调用 core 层（Signer / ChainClient / AuditLog）
    - 将 AiteError 转为结构化 `{"ok": False, ...}` 结果
    - 结构化日志：只记录 name / turn_id / code，不记录敏感字段
    """

    def __init__(self, signer: Signer, chain: ChainClient, audit: AuditLog) -> None:
        self.signer = signer
        self.chain = chain
        self.audit = audit

    def call(self, name: str, args: dict, turn_id: str | None = None) -> dict:
        logger.info("tool.call.enter name=%s turn_id=%s", name, turn_id)
        try:
            method = getattr(self, f"_tool_{name}", None)
            if method is None:
                logger.warning(
                    "tool.call.exit name=%s turn_id=%s ok=False code=UNKNOWN_TOOL",
                    name,
                    turn_id,
                )
                return {
                    "ok": False,
                    "code": "UNKNOWN_TOOL",
                    "message": name,
                    "details": {},
                }
            result = method(args, turn_id=turn_id)
            logger.info(
                "tool.call.exit name=%s turn_id=%s ok=%s",
                name,
                turn_id,
                result.get("ok"),
            )
            return result
        except AiteError as e:
            logger.warning(
                "tool.call.exit name=%s turn_id=%s ok=False code=%s",
                name,
                turn_id,
                e.code,
            )
            return {
                "ok": False,
                "code": e.code,
                "message": e.message,
                "details": e.details,
            }

    # ------------------------------------------------------------ read tools
    def _tool_get_wallet_address(self, args, *, turn_id=None):
        return {"ok": True, "address": self.signer.ks.address}

    def _tool_get_eth_balance(self, args, *, turn_id=None):
        bal = self.chain.get_balance(self.signer.ks.address)
        return {
            "ok": True,
            "balance_wei": bal,
            "balance_eth": str((Decimal(bal) / Decimal(10**18)).normalize()),
        }

    def _tool_get_erc20_balance(self, args, *, turn_id=None):
        token = to_checksum_address(args["token_address"])
        bal = self.chain.get_erc20_balance(token, self.signer.ks.address)
        decimals = self.chain.get_erc20_decimals(token)
        symbol = self.chain.get_erc20_symbol(token)
        human = Decimal(bal) / Decimal(10**decimals)
        return {
            "ok": True,
            "balance_base": bal,
            "balance_token": str(human),
            "decimals": decimals,
            "symbol": symbol,
        }

    # ------------------------------------------------------------ action tools
    def _build_intent(self, args: dict) -> TransferIntent:
        kind = args.get("kind", "erc20" if "token" in args else "eth")
        to = to_checksum_address(args["to"])
        memo = args.get("memo")
        if kind == "eth":
            return TransferIntent(
                kind="eth",
                to=to,
                amount_base=_eth_to_wei(args["amount_eth"]),
                token=None,
                memo=memo,
            )
        token = to_checksum_address(args["token"])
        decimals = self.chain.get_erc20_decimals(token)
        return TransferIntent(
            kind="erc20",
            to=to,
            amount_base=_token_to_base(args["amount_token"], decimals),
            token=token,
            memo=memo,
        )

    def _tool_estimate_transfer(self, args, *, turn_id=None):
        intent = self._build_intent(args)
        preview = self.signer.preview(intent)
        return {
            "ok": True,
            "decision": {
                "allow": preview.decision.allow,
                "code": preview.decision.code,
                "reason": preview.decision.reason,
                "requires_confirmation": preview.decision.requires_confirmation,
                "details": preview.decision.details,
            },
            "sim": (None if preview.sim is None else asdict(preview.sim)),
        }

    def _tool_send_eth(self, args, *, turn_id=None):
        intent = self._build_intent({**args, "kind": "eth"})
        logger.info(
            "tool.send_eth turn_id=%s to=%s token_fp=%s",
            turn_id,
            _redact_address(intent.to),
            _token_fingerprint(args.get("confirmation_token")),
        )
        rec = self.signer.execute(
            intent,
            turn_id=turn_id or "untracked",
            confirmation_token=args.get("confirmation_token"),
        )
        return {"ok": True, "record": _serialize_record(rec)}

    def _tool_send_erc20(self, args, *, turn_id=None):
        intent = self._build_intent({**args, "kind": "erc20"})
        logger.info(
            "tool.send_erc20 turn_id=%s to=%s token_addr=%s token_fp=%s",
            turn_id,
            _redact_address(intent.to),
            _redact_address(intent.token),
            _token_fingerprint(args.get("confirmation_token")),
        )
        rec = self.signer.execute(
            intent,
            turn_id=turn_id or "untracked",
            confirmation_token=args.get("confirmation_token"),
        )
        return {"ok": True, "record": _serialize_record(rec)}

    def _tool_get_transaction(self, args, *, turn_id=None):
        r = self.chain.wait_receipt(args["tx_hash"], timeout=0)
        if r is None:
            return {"ok": True, "status": "pending"}
        return {
            "ok": True,
            "status": "confirmed" if r.get("status") == 1 else "failed",
            "receipt": {
                k: (v.hex() if isinstance(v, (bytes, bytearray)) else v)
                for k, v in r.items()
                if k in ("blockNumber", "gasUsed", "status", "transactionHash")
            },
        }

    def _tool_list_recent_transactions(self, args, *, turn_id=None):
        from datetime import UTC, datetime, timedelta

        hours = args.get("since_hours", 24)
        limit = args.get("limit", 20)
        since = datetime.now(UTC) - timedelta(hours=hours)
        records = list(self.audit.iter_since(since))[-limit:]
        return {"ok": True, "records": [_serialize_record(r) for r in records]}
