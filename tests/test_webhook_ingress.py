"""TDD: durable 202 ingress and legacy mode rollback."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from condor.webhook.config import WebhookSettings
from condor.webhook.models import TrailingStop, WebhookStrategy
from condor.webhook.repository import WebhookRepository, reset_webhook_repository_for_tests
from condor.web.routes import webhooks as webhooks_mod


def _strategy(strategy_id: str = "s1") -> WebhookStrategy:
    return WebhookStrategy(
        strategy_id=strategy_id,
        name="S1",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=10,
        margin_quote=1.0,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(activation_price=0.015, trailing_delta=0.005),
        enabled=True,
        secret_hash="x",
        secret="test-secret",
    )


@pytest.fixture
def app_client(tmp_path: Path, monkeypatch):
    reset_webhook_repository_for_tests()
    db = tmp_path / "webhooks.db"
    repo = WebhookRepository(db)
    repo.open()
    monkeypatch.setattr(webhooks_mod, "get_webhook_repository", lambda: repo)
    monkeypatch.setattr(
        webhooks_mod,
        "load_webhook_settings",
        lambda: WebhookSettings(execution_mode="shadow", request_body_max_bytes=1024),
    )

    app = FastAPI()
    app.include_router(webhooks_mod.router, prefix="/api/v1")
    client = TestClient(app)
    yield client, repo, _strategy()
    repo.close()
    reset_webhook_repository_for_tests()


def test_durable_ingress_returns_202(app_client):
    client, repo, strategy = app_client
    with patch.object(webhooks_mod.StrategyStore, "authenticate", return_value=strategy):
        resp = client.post(
            "/api/v1/webhooks/tradingview/s1",
            headers={"X-Webhook-Secret": "test-secret"},
            json={"action": "buy", "symbol": "BTCUSD", "alert_id": "a1", "secret": "hide-me"},
        )
    assert resp.status_code == 202
    body = resp.json()
    assert body["duplicate"] is False
    assert body["request_id"]
    assert body["accepted_at"]
    row = repo.get_alert(body["request_id"])
    assert row["state"] == "accepted"
    assert row["payload"].get("secret") == "[REDACTED]"


def test_duplicate_delivery_returns_same_request_id(app_client):
    client, repo, strategy = app_client
    payload = {"action": "buy", "symbol": "BTCUSD", "alert_id": "dup1"}
    with patch.object(webhooks_mod.StrategyStore, "authenticate", return_value=strategy):
        r1 = client.post(
            "/api/v1/webhooks/tradingview/s1",
            headers={"X-Webhook-Secret": "test-secret"},
            json=payload,
        )
        r2 = client.post(
            "/api/v1/webhooks/tradingview/s1",
            headers={"X-Webhook-Secret": "test-secret"},
            json=payload,
        )
    assert r1.status_code == 202
    assert r2.status_code == 202
    assert r1.json()["request_id"] == r2.json()["request_id"]
    assert r2.json()["duplicate"] is True
    assert repo.count_alerts(strategy_id="s1") == 1


def test_auth_failure_is_401_and_writes_nothing(app_client):
    client, repo, _strategy_obj = app_client
    with patch.object(webhooks_mod.StrategyStore, "authenticate", side_effect=PermissionError()):
        resp = client.post(
            "/api/v1/webhooks/tradingview/s1",
            headers={"X-Webhook-Secret": "bad"},
            json={"action": "buy"},
        )
    assert resp.status_code == 401
    assert repo.count_alerts() == 0


def test_disabled_strategy_is_403(app_client):
    client, repo, strategy = app_client
    strategy.enabled = False
    with patch.object(webhooks_mod.StrategyStore, "authenticate", return_value=strategy):
        resp = client.post(
            "/api/v1/webhooks/tradingview/s1",
            headers={"X-Webhook-Secret": "test-secret"},
            json={"action": "buy", "alert_id": "d1"},
        )
    assert resp.status_code == 403
    assert repo.count_alerts() == 0


def test_invalid_action_is_400(app_client):
    client, repo, strategy = app_client
    with patch.object(webhooks_mod.StrategyStore, "authenticate", return_value=strategy):
        resp = client.post(
            "/api/v1/webhooks/tradingview/s1",
            headers={"X-Webhook-Secret": "test-secret"},
            json={"action": "hold"},
        )
    assert resp.status_code == 400
    assert repo.count_alerts() == 0


def test_oversized_body_is_413(app_client):
    client, repo, strategy = app_client
    with patch.object(webhooks_mod.StrategyStore, "authenticate", return_value=strategy):
        resp = client.post(
            "/api/v1/webhooks/tradingview/s1",
            headers={"X-Webhook-Secret": "test-secret", "Content-Type": "application/json"},
            content=b'{"action":"buy","pad":"' + b"x" * 2000 + b'"}',
        )
    assert resp.status_code == 413
    assert repo.count_alerts() == 0


def test_legacy_mode_still_executes_synchronously(tmp_path: Path, monkeypatch):
    reset_webhook_repository_for_tests()
    monkeypatch.setattr(
        webhooks_mod,
        "load_webhook_settings",
        lambda: WebhookSettings(execution_mode="legacy"),
    )
    strategy = _strategy()
    mock_service = AsyncMock()
    mock_service.handle_alert = AsyncMock(
        return_value={"status": "entered", "strategy_id": "s1", "trade_id": "t1"}
    )
    monkeypatch.setattr(webhooks_mod, "build_entry_service", lambda: mock_service)

    app = FastAPI()
    app.include_router(webhooks_mod.router, prefix="/api/v1")
    client = TestClient(app)
    with patch.object(webhooks_mod.StrategyStore, "authenticate", return_value=strategy):
        resp = client.post(
            "/api/v1/webhooks/tradingview/s1",
            headers={"X-Webhook-Secret": "test-secret"},
            json={"action": "buy", "alert_id": "legacy1"},
        )
    assert resp.status_code == 200
    assert resp.json()["status"] == "entered"
    mock_service.handle_alert.assert_awaited_once()
