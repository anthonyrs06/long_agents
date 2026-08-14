"""TDD: durable SQLite webhook repository."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from condor.webhook.idempotency import IdempotencyStore
from condor.webhook.repository import WebhookRepository, redact_payload_secrets


@pytest.fixture
def repo(tmp_path: Path) -> WebhookRepository:
    db = tmp_path / "webhooks.db"
    r = WebhookRepository(db)
    r.open()
    yield r
    r.close()


def test_open_applies_migrations_and_wal(repo: WebhookRepository, tmp_path: Path):
    assert repo.schema_version() >= 1
    conn = sqlite3.connect(tmp_path / "webhooks.db")
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert mode.lower() == "wal"


def test_accept_alert_is_idempotent(repo: WebhookRepository):
    first = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:a1",
        strategy_snapshot={"strategy_id": "s1", "margin_quote": 1},
        payload={"action": "buy", "secret": "should-redact"},
    )
    second = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:a1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy", "secret": "x"},
    )
    assert first.duplicate is False
    assert first.request_id
    assert second.duplicate is True
    assert second.request_id == first.request_id
    row = repo.get_alert(first.request_id)
    assert row is not None
    assert row["state"] == "accepted"
    assert "should-redact" not in json.dumps(row["payload"])
    assert row["payload"].get("secret") == "[REDACTED]"


def test_concurrent_accept_produces_one_row(repo: WebhookRepository):
    results = []

    def _accept():
        results.append(
            repo.accept_alert(
                strategy_id="s1",
                idempotency_key="s1:race",
                strategy_snapshot={"strategy_id": "s1"},
                payload={"action": "buy"},
            )
        )

    threads = [threading.Thread(target=_accept) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8
    request_ids = {r.request_id for r in results}
    assert len(request_ids) == 1
    assert sum(1 for r in results if not r.duplicate) == 1
    assert repo.count_alerts(strategy_id="s1") == 1


def test_claim_and_lease_expiry(repo: WebhookRepository):
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:c1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
        now=1000.0,
    )
    claimed = repo.claim_next(worker_id="w1", lease_ttl_sec=1, now=1000.0)
    assert claimed is not None
    assert claimed["request_id"] == accepted.request_id
    assert claimed["state"] == "processing"
    # Same worker cannot claim another for same strategy while leased
    none = repo.claim_next(worker_id="w2", lease_ttl_sec=1, now=1000.5)
    assert none is None
    # After lease expiry, another worker can reclaim
    reclaimed = repo.claim_next(worker_id="w2", lease_ttl_sec=30, now=1002.0)
    assert reclaimed is not None
    assert reclaimed["request_id"] == accepted.request_id
    assert reclaimed["lease_owner"] == "w2"


def test_state_transitions_and_runtime_state(repo: WebhookRepository):
    a = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:t1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    claimed = repo.claim_next(worker_id="w1", lease_ttl_sec=60, now=time.time())
    assert claimed is not None
    repo.mark_submitted(a.request_id, attempt_id="att1")
    repo.bind_executor(
        request_id=a.request_id,
        strategy_id="s1",
        executor_id="ex1",
        trade_id="s1_trade",
        side=1,
    )
    repo.mark_executed(a.request_id)
    row = repo.get_alert(a.request_id)
    assert row["state"] == "executed"
    binding = repo.get_binding_by_executor("ex1")
    assert binding["trade_id"] == "s1_trade"
    repo.set_runtime("cooldown:s1", "123.4")
    assert repo.get_runtime("cooldown:s1") == "123.4"


def test_retry_wait_and_dead_letter(repo: WebhookRepository):
    a = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:r1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    repo.claim_next(worker_id="w1", lease_ttl_sec=60, now=1000.0)
    repo.mark_retry_wait(a.request_id, next_attempt_at=2000.0, error="hb down")
    assert repo.claim_next(worker_id="w1", lease_ttl_sec=60, now=1500.0) is None
    claimed = repo.claim_next(worker_id="w1", lease_ttl_sec=60, now=2001.0)
    assert claimed is not None
    repo.mark_dead_letter(a.request_id, error="too many retries")
    row = repo.get_alert(a.request_id)
    assert row["state"] == "dead_letter"
    assert "too many" in row["terminal_error"]


def test_manual_retry_requeues_dead_letter(repo: WebhookRepository):
    a = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:m1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    repo.claim_next(worker_id="w1", lease_ttl_sec=60, now=1.0)
    repo.mark_dead_letter(a.request_id, error="boom")
    ok = repo.requeue_for_retry(a.request_id, actor="admin")
    assert ok is True
    row = repo.get_alert(a.request_id)
    assert row["state"] == "accepted"
    assert row["retry_count"] == 0
    audit = repo.list_audit(limit=10)
    assert any(e["action"] == "manual_retry" for e in audit)


def test_list_activity_paginated(repo: WebhookRepository):
    for i in range(5):
        repo.accept_alert(
            strategy_id="s1",
            idempotency_key=f"s1:p{i}",
            strategy_snapshot={"strategy_id": "s1"},
            payload={"action": "buy", "n": i},
        )
    page1 = repo.list_activity(strategy_id="s1", limit=2, offset=0)
    page2 = repo.list_activity(strategy_id="s1", limit=2, offset=2)
    assert len(page1) == 2
    assert len(page2) == 2
    assert page1[0]["request_id"] != page2[0]["request_id"]


def test_queue_stats(repo: WebhookRepository):
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:q1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    stats = repo.queue_stats(strategy_id="s1")
    assert stats["pending_count"] == 1
    assert stats["processing_count"] == 0
    assert stats["oldest_queued_age_sec"] is not None


def test_import_legacy_idempotency_and_trades(repo: WebhookRepository, tmp_path: Path):
    trades_root = tmp_path / "webhook_trades"
    strat = trades_root / "s1"
    strat.mkdir(parents=True)
    IdempotencyStore(trades_root / "_idempotency.json").mark("s1:legacy1")
    (strat / "trades.jsonl").write_text(
        json.dumps(
            {
                "ts": "2026-01-01T00:00:00Z",
                "event": "entry",
                "trade_id": "s1_20260101",
                "executor_id": "ex_legacy",
                "side": "long",
                "status": "entered",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    imported = repo.import_legacy(trades_root)
    assert imported["idempotency_keys"] >= 1
    assert imported["trade_events"] >= 1
    # Second import is a no-op for already imported keys
    imported2 = repo.import_legacy(trades_root)
    assert imported2["idempotency_keys"] == 0
    # Accepting the same key is a duplicate
    dup = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:legacy1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    assert dup.duplicate is True


def test_n_minus_one_migration_upgrade(tmp_path: Path):
    """Create a v0-shaped DB and ensure open() upgrades to current."""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE alerts (
            request_id TEXT PRIMARY KEY,
            strategy_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            strategy_snapshot TEXT NOT NULL,
            payload TEXT NOT NULL,
            received_at REAL NOT NULL,
            state TEXT NOT NULL,
            lease_owner TEXT,
            lease_expires_at REAL,
            retry_count INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL,
            terminal_error TEXT,
            UNIQUE(strategy_id, idempotency_key)
        )
        """
    )
    conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (1, '2026-01-01')")
    conn.commit()
    conn.close()

    r = WebhookRepository(db)
    r.open()
    assert r.schema_version() >= 1
    # Ensure newer tables exist after upgrade path (v1 is baseline; reopen is idempotent)
    r.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:mig",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    r.close()


def test_redact_payload_secrets():
    out = redact_payload_secrets({"action": "buy", "secret": "abc", "nested": {"token": "x"}})
    assert out["secret"] == "[REDACTED]"
    assert out["nested"]["token"] == "[REDACTED]"
    assert out["action"] == "buy"


def test_compact_old_terminal_rows(repo: WebhookRepository):
    a = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:old",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy", "big": "x" * 100},
    )
    # Force old received_at
    repo._conn.execute(
        "UPDATE alerts SET state='executed', received_at=? WHERE request_id=?",
        (1.0, a.request_id),
    )
    repo._conn.commit()
    n = repo.compact_terminal(retention_days=1, now=time.time())
    assert n >= 1
    row = repo.get_alert(a.request_id)
    assert row["payload"] == {}
