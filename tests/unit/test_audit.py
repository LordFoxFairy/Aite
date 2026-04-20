import json
import threading
from datetime import UTC, datetime

from aite.core.audit import AuditLog
from aite.core.types import (
    PolicyDecision,
    TransferIntent,
    TxRecordDraft,
)


def _make_draft(turn_id="t1", status="rejected"):
    intent = TransferIntent(
        kind="eth", to="0x" + "a" * 40, amount_base=10**15, token=None, memo=None
    )
    policy = PolicyDecision(
        allow=False, reason="not allowed", code="RECIPIENT_NOT_ALLOWLISTED",
        details={}, requires_confirmation=False,
        confirmation_token=None, confirmation_expires_at=None,
    )
    return TxRecordDraft(
        turn_id=turn_id, tx_hash=None, intent=intent, sim=None,
        policy=policy, status=status, nonce=None, prompt_hash=None,
    )


def test_append_populates_timestamp_and_hashes(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    rec = log.append(_make_draft())
    assert rec.prev_hash == "0" * 64  # 初始
    assert len(rec.entry_hash) == 64
    assert isinstance(rec.timestamp, datetime)


def test_hash_chain_links_sequentially(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    r1 = log.append(_make_draft(turn_id="t1"))
    r2 = log.append(_make_draft(turn_id="t2"))
    assert r2.prev_hash == r1.entry_hash
    assert r2.entry_hash != r1.entry_hash


def test_verify_chain_ok(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for i in range(5):
        log.append(_make_draft(turn_id=f"t{i}"))
    assert log.verify_chain() is True


def test_verify_chain_detects_tamper(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for i in range(3):
        log.append(_make_draft(turn_id=f"t{i}"))
    # 篡改第一条
    lines = path.read_text().splitlines()
    obj = json.loads(lines[0])
    obj["intent"]["amount_base"] = 99
    lines[0] = json.dumps(obj)
    path.write_text("\n".join(lines) + "\n")
    assert log.verify_chain() is False


def test_iter_by_turn_returns_status_history(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append(_make_draft(turn_id="t1", status="pending_confirmation"))
    log.append(_make_draft(turn_id="t2", status="rejected"))
    log.append(_make_draft(turn_id="t1", status="token_consumed"))
    log.append(_make_draft(turn_id="t1", status="submitted"))
    history = log.iter_by_turn("t1")
    assert [r.status for r in history] == [
        "pending_confirmation", "token_consumed", "submitted"
    ]


def test_latest_for_turn(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append(_make_draft(turn_id="t1", status="pending_confirmation"))
    log.append(_make_draft(turn_id="t1", status="expired"))
    r = log.latest_for_turn("t1")
    assert r.status == "expired"


def test_iter_since(tmp_path, monkeypatch):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append(_make_draft(turn_id="t1"))
    # 伪造一条未来时间的条目由 log 内部完成；这里只验证 filter API
    from datetime import timedelta
    now = datetime.now(UTC)
    long_ago = now - timedelta(days=10)
    records = list(log.iter_since(long_ago))
    assert len(records) == 1


def test_concurrent_append_keeps_chain_intact(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    def worker(i):
        log.append(_make_draft(turn_id=f"t{i}"))
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert log.verify_chain() is True
    lines = (tmp_path / "audit.jsonl").read_text().strip().splitlines()
    assert len(lines) == 20
