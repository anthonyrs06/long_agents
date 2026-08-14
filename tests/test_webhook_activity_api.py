"""TDD: trades activity merge, queue status, and manual retry API."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from condor.web.auth import get_current_user
from condor.web.models import WebUser
from condor.webhook.config import WebhookSettings
from condor.webhook.contracts import ActivityEvent, ExecutionMode, QueueStatus
from condor.webhook.ledger import TradeLedger
from condor.webhook.repository import WebhookRepository, reset_webhook_repository_for_tests
from condor.web.routes import webhook_strategies as strategies_mod


@pytest.fixture
def activity_client(tmp_path: Path, monkeypatch):
    reset_webhook_repository_for_tests()
    db = tmp_path / "webhooks.db"
    repo = WebhookRepository(db)
    repo.open()
    monkeypatch.setattr(strategies_mod, "get_webhook_repository", lambda: repo)
    monkeypatch.setattr(
        strategies_mod,
        "load_webhook_settings",
        lambda: WebhookSettings(execution_mode="shadow"),
    )
    monkeypatch.setattr(TradeLedger, "__init__", lambda self, root=None: setattr(self, "root", tmp_path / "ledger"))

    app = FastAPI()
    app.include_router(strategies_mod.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: WebUser(
        id=1, username="admin", role="admin"
    )
    client = TestClient(app)
    yield client, repo, tmp_path
    repo.close()
    reset_webhook_repository_for_tests()


def test_contracts_export_shapes():
    assert "legacy" in ExecutionMode.__args__
    assert "shadow" in ExecutionMode.__args__
    assert "live" in ExecutionMode.__args__
    # TypedDict / dataclass field presence
    assert "request_id" in ActivityEvent.__annotations__
    assert "pending_count" in QueueStatus.__annotations__


def test_trades_returns_sqlite_activity_and_queue(activity_client):
    client, repo, _tmp = activity_client
    a = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:a1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    with patch.object(strategies_mod.StrategyStore, "exists", return_value=True):
        resp = client.get("/api/v1/webhook-strategies/s1/trades")
    assert resp.status_code == 200
    body = resp.json()
    assert body["strategy_id"] == "s1"
    assert body["queue"]["pending_count"] == 1
    assert body["queue"]["processing_count"] == 0
    assert any(e.get("request_id") == a.request_id for e in body["events"])


def test_trades_supports_offset(activity_client):
    client, repo, _tmp = activity_client
    for i in range(3):
        repo.accept_alert(
            strategy_id="s1",
            idempotency_key=f"s1:o{i}",
            strategy_snapshot={"strategy_id": "s1"},
            payload={"action": "buy", "n": i},
        )
    with patch.object(strategies_mod.StrategyStore, "exists", return_value=True):
        page0 = client.get(
            "/api/v1/webhook-strategies/s1/trades",
            params={"limit": 1, "offset": 0},
        ).json()
        page1 = client.get(
            "/api/v1/webhook-strategies/s1/trades",
            params={"limit": 1, "offset": 1},
        ).json()
    assert len(page0["events"]) == 1
    assert len(page1["events"]) == 1
    assert page0["events"][0]["request_id"] != page1["events"][0]["request_id"]


def test_trades_legacy_falls_back_to_ledger(tmp_path: Path, monkeypatch):
    reset_webhook_repository_for_tests()
    db = tmp_path / "webhooks.db"
    repo = WebhookRepository(db)
    repo.open()
    monkeypatch.setattr(strategies_mod, "get_webhook_repository", lambda: repo)
    monkeypatch.setattr(
        strategies_mod,
        "load_webhook_settings",
        lambda: WebhookSettings(execution_mode="legacy"),
    )
    ledger_root = tmp_path / "ledger"
    strat = ledger_root / "s1"
    strat.mkdir(parents=True)
    (strat / "trades.jsonl").write_text(
        json.dumps(
            {
                "ts": "2026-01-01T00:00:00Z",
                "event": "entry",
                "trade_id": "t1",
                "status": "entered",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        TradeLedger, "__init__", lambda self, root=None: setattr(self, "root", ledger_root)
    )

    app = FastAPI()
    app.include_router(strategies_mod.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: WebUser(
        id=1, username="admin", role="admin"
    )
    client = TestClient(app)

    with patch.object(strategies_mod.StrategyStore, "exists", return_value=True):
        resp = client.get("/api/v1/webhook-strategies/s1/trades")
    assert resp.status_code == 200
    body = resp.json()
    assert body["queue"]["pending_count"] == 0
    assert any(e.get("trade_id") == "t1" for e in body["events"])

    repo.close()
    reset_webhook_repository_for_tests()


def test_queue_status_endpoint(activity_client):
    client, repo, _tmp = activity_client
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:q1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    with patch.object(strategies_mod.StrategyStore, "exists", return_value=True):
        resp = client.get("/api/v1/webhook-strategies/queue-status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["pending_count"] == 1
    assert "dead_letter_count" in body


def test_manual_retry_requeues_dead_letter(activity_client):
    client, repo, _tmp = activity_client
    a = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:r1",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    repo.claim_next(worker_id="w1", lease_ttl_sec=60, now=1.0)
    repo.mark_dead_letter(a.request_id, error="boom")

    with patch.object(strategies_mod.StrategyStore, "exists", return_value=True):
        resp = client.post(
            f"/api/v1/webhook-strategies/s1/alerts/{a.request_id}/retry"
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["request_id"] == a.request_id
    row = repo.get_alert(a.request_id)
    assert row["state"] == "accepted"
    audit = repo.list_audit(limit=5)
    assert any(e["action"] == "manual_retry" for e in audit)


def test_manual_retry_404_when_not_requeueable(activity_client):
    client, repo, _tmp = activity_client
    a = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:r2",
        strategy_snapshot={"strategy_id": "s1"},
        payload={"action": "buy"},
    )
    with patch.object(strategies_mod.StrategyStore, "exists", return_value=True):
        resp = client.post(
            f"/api/v1/webhook-strategies/s1/alerts/{a.request_id}/retry"
        )
    assert resp.status_code == 404
