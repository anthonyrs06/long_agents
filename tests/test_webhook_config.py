"""TDD: webhook execution configuration contract."""

from __future__ import annotations

import os

import pytest

from condor.webhook.config import WebhookSettings, load_webhook_settings


def test_defaults_are_safe_for_local_mac():
    settings = load_webhook_settings(environ={})
    assert settings.execution_mode == "legacy"
    assert settings.lease_ttl_sec == 60
    assert settings.worker_poll_ms == 100
    assert settings.max_retries == 4
    assert settings.retry_base_sec == 1.0
    assert settings.circuit_breaker_failures == 5
    assert settings.circuit_breaker_window_sec == 600
    assert settings.request_body_max_bytes == 65536
    assert settings.activity_retention_days == 90
    assert settings.backup_interval_sec == 3600
    assert settings.stale_alert_age_sec == 300
    assert settings.orphan_hl_flat_confirm_polls == 3
    assert settings.orphan_hl_flat_confirm_sec == pytest.approx(120.0)


def test_execution_mode_from_env():
    settings = load_webhook_settings(environ={"WEBHOOK_EXECUTION_MODE": "shadow"})
    assert settings.execution_mode == "shadow"


def test_invalid_execution_mode_rejected():
    with pytest.raises(ValueError, match="execution_mode"):
        load_webhook_settings(environ={"WEBHOOK_EXECUTION_MODE": "turbo"})


def test_strategy_mode_cannot_exceed_global_ceiling():
    settings = WebhookSettings(execution_mode="shadow")
    assert settings.effective_mode_for_strategy("live") == "shadow"
    assert settings.effective_mode_for_strategy("legacy") == "legacy"
    settings_live = WebhookSettings(execution_mode="live")
    assert settings_live.effective_mode_for_strategy("shadow") == "shadow"
    assert settings_live.effective_mode_for_strategy("live") == "live"


def test_numeric_overrides():
    settings = load_webhook_settings(
        environ={
            "WEBHOOK_LEASE_TTL_SEC": "90",
            "WEBHOOK_STALE_PRICE_PCT": "0.02",
            "WEBHOOK_BACKUP_DEST": "/tmp/webhook-backups",
            "WEBHOOK_ORPHAN_HL_FLAT_CONFIRM_POLLS": "5",
            "WEBHOOK_ORPHAN_HL_FLAT_CONFIRM_SEC": "180.0",
            "WEBHOOK_STALE_ALERT_AGE_SEC": "600",
        }
    )
    assert settings.lease_ttl_sec == 90
    assert settings.stale_price_pct == pytest.approx(0.02)
    assert settings.backup_dest == "/tmp/webhook-backups"
    assert settings.orphan_hl_flat_confirm_polls == 5
    assert settings.orphan_hl_flat_confirm_sec == pytest.approx(180.0)
    assert settings.stale_alert_age_sec == 600


def test_os_environ_used_when_not_passed(monkeypatch):
    monkeypatch.setenv("WEBHOOK_EXECUTION_MODE", "live")
    settings = load_webhook_settings()
    assert settings.execution_mode == "live"
    monkeypatch.delenv("WEBHOOK_EXECUTION_MODE", raising=False)
