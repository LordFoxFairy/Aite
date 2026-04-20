from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from eth_utils import keccak

from aite.core.types import (
    PolicyDecision,
    SimResult,
    TransferIntent,
    TxRecord,
    TxRecordDraft,
)

logger = logging.getLogger(__name__)

_ZERO_HASH = "0" * 64


def _canonical_json(obj: dict) -> str:
    """Deterministic JSON for hashing (sorted keys, no spaces)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_default)


def _default(o):
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, set):
        return sorted(o)
    raise TypeError(f"Cannot serialize {type(o)}")


def _hash_record(rec_dict: dict) -> str:
    # 移除 entry_hash 自身，其余参与哈希
    cloned = {k: v for k, v in rec_dict.items() if k != "entry_hash"}
    return keccak(_canonical_json(cloned).encode("utf-8")).hex()


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self._lock = threading.Lock()

    def append(self, draft: TxRecordDraft) -> TxRecord:
        with self._lock, open(self.path, "r+", encoding="utf-8") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                prev_hash = self._read_last_entry_hash(f)
                record = TxRecord(
                    turn_id=draft.turn_id,
                    tx_hash=draft.tx_hash,
                    intent=draft.intent,
                    sim=draft.sim,
                    policy=self._maybe_hash_token(draft.policy),
                    status=draft.status,
                    nonce=draft.nonce,
                    prompt_hash=draft.prompt_hash,
                    timestamp=datetime.now(UTC),
                    prev_hash=prev_hash,
                    entry_hash="",  # 先占位
                )
                rec_dict = _to_jsonable(record)
                entry_hash = _hash_record(rec_dict)
                rec_dict["entry_hash"] = entry_hash
                final = replace(record, entry_hash=entry_hash)

                f.seek(0, 2)  # end
                f.write(_canonical_json(rec_dict) + "\n")
                f.flush()
                os.fsync(f.fileno())

                logger.info(
                    "audit.append turn_id=%s status=%s entry_hash=%s",
                    draft.turn_id,
                    draft.status,
                    entry_hash[:8],
                )

                # 返回给调用方的 record 里 policy.confirmation_token 保留 raw
                return replace(final, policy=draft.policy)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    def _read_last_entry_hash(self, f) -> str:
        # 向后定位最后一条完整的 JSONL 记录。
        # 按块扩展读取窗口，直到窗口内至少包含一个完整换行分隔符为止，
        # 避免单条 record 超过固定 tail 窗口导致读到半行 JSON。
        f.seek(0, 2)
        size = f.tell()
        if size == 0:
            return _ZERO_HASH
        window = 4096
        while True:
            start = max(0, size - window)
            f.seek(start)
            buf = f.read().rstrip(b"\n" if isinstance(f.read(0), bytes) else "\n")
            # 若窗口覆盖整个文件，就无需再扩大
            if start == 0:
                break
            # 窗口未覆盖到文件头，必须包含至少一个换行才能确认"最后完整行"是完整的
            if (b"\n" if isinstance(buf, bytes) else "\n") in buf:
                break
            if window >= size:
                break
            window *= 2
        text = buf.decode("utf-8") if isinstance(buf, bytes) else buf
        lines = text.strip().splitlines()
        if not lines:
            return _ZERO_HASH
        last = json.loads(lines[-1])
        return last["entry_hash"]

    def _maybe_hash_token(self, p: PolicyDecision) -> PolicyDecision:
        """审计存储层：若 token 是 raw (不是 64-hex)，替换为 sha256 hex。"""
        if p.confirmation_token is None:
            return p
        tok = p.confirmation_token
        # 64 hex chars = 已经是 hash；否则按 raw 处理
        is_hashed = len(tok) == 64 and all(c in "0123456789abcdef" for c in tok.lower())
        if is_hashed:
            return p
        hashed = hashlib.sha256(tok.encode("utf-8")).hexdigest()
        return replace(p, confirmation_token=hashed)

    def iter_since(self, since: datetime) -> Iterator[TxRecord]:
        for line in self.path.read_text().splitlines():
            if not line.strip():
                continue
            rec = _from_jsonable(json.loads(line))
            if rec.timestamp >= since:
                yield rec

    def iter_by_turn(self, turn_id: str) -> list[TxRecord]:
        out = []
        for line in self.path.read_text().splitlines():
            if not line.strip():
                continue
            rec = _from_jsonable(json.loads(line))
            if rec.turn_id == turn_id:
                out.append(rec)
        return out

    def latest_for_turn(self, turn_id: str) -> TxRecord | None:
        hist = self.iter_by_turn(turn_id)
        return hist[-1] if hist else None

    def verify_chain(self) -> bool:
        prev = _ZERO_HASH
        for line in self.path.read_text().splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            if obj["prev_hash"] != prev:
                logger.warning(
                    "audit.verify_chain tamper detected: prev_hash mismatch at entry %s",
                    obj.get("entry_hash", "?")[:8],
                )
                return False
            recomputed = _hash_record({k: v for k, v in obj.items() if k != "entry_hash"})
            if recomputed != obj["entry_hash"]:
                logger.warning(
                    "audit.verify_chain tamper detected: entry_hash mismatch at entry %s",
                    obj.get("entry_hash", "?")[:8],
                )
                return False
            prev = obj["entry_hash"]
        logger.info("audit.verify_chain ok")
        return True


def _to_jsonable(rec: TxRecord) -> dict:
    return {
        "turn_id": rec.turn_id,
        "tx_hash": rec.tx_hash,
        "intent": {
            "kind": rec.intent.kind, "to": rec.intent.to,
            "amount_base": rec.intent.amount_base,
            "token": rec.intent.token, "memo": rec.intent.memo,
        },
        "sim": (None if rec.sim is None else {
            "ok": rec.sim.ok, "gas_estimate": rec.sim.gas_estimate,
            "fee_wei": rec.sim.fee_wei,
            "balance_before_base": rec.sim.balance_before_base,
            "balance_after_base": rec.sim.balance_after_base,
            "eth_balance_after_wei": rec.sim.eth_balance_after_wei,
            "revert_reason": rec.sim.revert_reason,
        }),
        "policy": {
            "allow": rec.policy.allow, "reason": rec.policy.reason,
            "code": rec.policy.code, "details": rec.policy.details,
            "requires_confirmation": rec.policy.requires_confirmation,
            "confirmation_token": rec.policy.confirmation_token,
            "confirmation_expires_at": (
                rec.policy.confirmation_expires_at.isoformat()
                if rec.policy.confirmation_expires_at else None
            ),
        },
        "status": rec.status,
        "nonce": rec.nonce,
        "prompt_hash": rec.prompt_hash,
        "timestamp": rec.timestamp.isoformat(),
        "prev_hash": rec.prev_hash,
        "entry_hash": rec.entry_hash,
    }


def _from_jsonable(obj: dict) -> TxRecord:
    intent = TransferIntent(**obj["intent"])
    sim = SimResult(**obj["sim"]) if obj["sim"] else None
    policy_d = obj["policy"].copy()
    if policy_d.get("confirmation_expires_at"):
        policy_d["confirmation_expires_at"] = datetime.fromisoformat(
            policy_d["confirmation_expires_at"]
        )
    policy = PolicyDecision(**policy_d)
    return TxRecord(
        turn_id=obj["turn_id"], tx_hash=obj["tx_hash"],
        intent=intent, sim=sim, policy=policy,
        status=obj["status"], nonce=obj["nonce"],
        prompt_hash=obj["prompt_hash"],
        timestamp=datetime.fromisoformat(obj["timestamp"]),
        prev_hash=obj["prev_hash"], entry_hash=obj["entry_hash"],
    )
