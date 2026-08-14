"""TDD: webhook liveness/readiness and Telegram alerter dedupe."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from condor.webhook.alerts import WebhookAlerter
from condor.webhook.config import WebhookSettings
from condor.webhook.repository import WebhookRepository, reset_webhook_repository_for_tests
from condor.web.routes import webhook_health as health_mod


@pytest.fixture
def health_client(tmp_path: Path, monkeypatch):
    reset_webhook_repository_for_tests()
    db = tmp_path / "webhooks.db"
    repo = WebhookRepository(db)
    repo.open()
    monkeypatch.setattr(health_mod, "get_webhook_repository", lambda: repo)
    monkeypatch.setattr(
        health_mod,
        "load_webhook_settings",
        lambda: WebhookSettings(
            execution_mode="live",
            worker_heartbeat_max_sec=5,
        ),
    )
    monkeypatch.delenv("WEB_URL", raising=False)

    app = FastAPI()
    app.include_router(health_mod.router, prefix="/api/v1")
    client = TestClient(app)
    yield client, repo
    repo.close()
    reset_webhook_repository_for_tests()


def test_live_is_public_and_ok(health_client):
    client, _repo = health_client
    resp = client.get("/api/v1/webhooks/health/live")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_ready_ok_when_gates_pass(health_client, monkeypatch):
    client, repo = health_client
    repo.set_runtime("worker_heartbeat", str(time.time()))
    repo.set_runtime("reconcile_complete", "1")
    monkeypatch.setenv("WEB_URL", "https://example.ngrok.app")

    resp = client.get("/api/v1/webhooks/health/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["checks"]["sqlite"] is True
    assert body["checks"]["worker_heartbeat"] is True
    assert body["checks"]["reconcile_complete"] is True
    assert body["checks"]["web_url"] is True


def test_ready_503_when_heartbeat_stale(health_client, monkeypatch):
    client, repo = health_client
    repo.set_runtime("worker_heartbeat", str(time.time() - 60))
    repo.set_runtime("reconcile_complete", "1")
    monkeypatch.setenv("WEB_URL", "https://example.ngrok.app")

    resp = client.get("/api/v1/webhooks/health/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["worker_heartbeat"] is False
    assert "worker_heartbeat" in body["reasons"]


def test_ready_skips_worker_and_reconcile_in_legacy(tmp_path: Path, monkeypatch):
    reset_webhook_repository_for_tests()
    db = tmp_path / "webhooks.db"
    repo = WebhookRepository(db)
    repo.open()
    monkeypatch.setattr(health_mod, "get_webhook_repository", lambda: repo)
    monkeypatch.setattr(
        health_mod,
        "load_webhook_settings",
        lambda: WebhookSettings(execution_mode="legacy"),
    )
    monkeypatch.delenv("WEB_URL", raising=False)

    app = FastAPI()
    app.include_router(health_mod.router, prefix="/api/v1")
    client = TestClient(app)

    resp = client.get("/api/v1/webhooks/health/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["checks"]["worker_heartbeat"] is True
    assert body["checks"]["reconcile_complete"] is True
    # WEB_URL optional — missing does not fail readiness
    assert body["status"] == "ok"

    repo.close()
    reset_webhook_repository_for_tests()


def test_alerter_dedupes_within_cooldown():
    sent: list[tuple[str, dict]] = []
    alerter = WebhookAlerter(cooldown_sec=60.0, send=lambda kind, payload: sent.append((kind, payload)))
    alerter.notify("dead_letter", {"strategy_id": "s1", "request_id": "r1"})
    alerter.notify("dead_letter", {"strategy_id": "s1", "request_id": "r2"})
    alerter.notify("dead_letter", {"strategy_id": "s2", "request_id": "r3"})
    assert len(sent) == 2
    assert sent[0][0] == "dead_letter"
    assert sent[0][1]["strategy_id"] == "s1"
    assert sent[1][1]["strategy_id"] == "s2"
