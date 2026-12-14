"""Typed webhook execution settings (env-backed)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

_MODE_RANK = {"legacy": 0, "shadow": 1, "live": 2}
_VALID_MODES = set(_MODE_RANK)


@dataclass(frozen=True)
class WebhookSettings:
    execution_mode: str = "legacy"
    lease_ttl_sec: int = 60
    worker_poll_ms: int = 100
    max_retries: int = 4
    retry_base_sec: float = 1.0
    retry_jitter_sec: float = 0.25
    circuit_breaker_failures: int = 5
    circuit_breaker_window_sec: int = 600
    ambiguous_create_grace_sec: float = 5.0
    ambiguous_create_match_window_sec: float = 30.0
    stale_alert_age_sec: int = 300
    stale_price_pct: float = 0.01
    trading_rules_cache_ttl_sec: int = 300
    request_body_max_bytes: int = 65536
    per_strategy_rate_per_min: int = 60
    queue_age_alert_sec: int = 30
    worker_heartbeat_max_sec: int = 5
    disk_free_min_mb: int = 512
    activity_retention_days: int = 90
    backup_interval_sec: int = 3600
    backup_dest: str = ""
    hummingbot_timeout_sec: float = 15.0
    reconcile_poll_sec: float = 4.0
    full_reconcile_sec: float = 60.0
    orphan_hl_flat_confirm_polls: int = 3
    orphan_hl_flat_confirm_sec: float = 120.0

    def effective_mode_for_strategy(self, strategy_mode: str | None) -> str:
        """Strategy cannot select a more permissive mode than the global ceiling."""
        global_mode = self.execution_mode
        if not strategy_mode:
            return global_mode
        sm = strategy_mode.strip().lower()
        if sm not in _VALID_MODES:
            return global_mode
        if _MODE_RANK[sm] > _MODE_RANK[global_mode]:
            return global_mode
        return sm


def _env_str(environ: Mapping[str, str], key: str, default: str) -> str:
    return str(environ.get(key, default)).strip() or default


def _env_int(environ: Mapping[str, str], key: str, default: int) -> int:
    raw = environ.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    return int(raw)


def _env_float(environ: Mapping[str, str], key: str, default: float) -> float:
    raw = environ.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    return float(raw)


def load_webhook_settings(environ: Mapping[str, str] | None = None) -> WebhookSettings:
    env = environ if environ is not None else os.environ
    mode = _env_str(env, "WEBHOOK_EXECUTION_MODE", "legacy").lower()
    if mode not in _VALID_MODES:
        raise ValueError(f"invalid WEBHOOK_EXECUTION_MODE / execution_mode: {mode!r}")
    return WebhookSettings(
        execution_mode=mode,
        lease_ttl_sec=_env_int(env, "WEBHOOK_LEASE_TTL_SEC", 60),
        worker_poll_ms=_env_int(env, "WEBHOOK_WORKER_POLL_MS", 100),
        max_retries=_env_int(env, "WEBHOOK_MAX_RETRIES", 4),
        retry_base_sec=_env_float(env, "WEBHOOK_RETRY_BASE_SEC", 1.0),
        retry_jitter_sec=_env_float(env, "WEBHOOK_RETRY_JITTER_SEC", 0.25),
        circuit_breaker_failures=_env_int(env, "WEBHOOK_CIRCUIT_BREAKER_FAILURES", 5),
        circuit_breaker_window_sec=_env_int(env, "WEBHOOK_CIRCUIT_BREAKER_WINDOW_SEC", 600),
        ambiguous_create_grace_sec=_env_float(env, "WEBHOOK_AMBIGUOUS_CREATE_GRACE_SEC", 5.0),
        ambiguous_create_match_window_sec=_env_float(
            env, "WEBHOOK_AMBIGUOUS_CREATE_MATCH_WINDOW_SEC", 30.0
        ),
        stale_alert_age_sec=_env_int(env, "WEBHOOK_STALE_ALERT_AGE_SEC", 300),
        stale_price_pct=_env_float(env, "WEBHOOK_STALE_PRICE_PCT", 0.01),
        trading_rules_cache_ttl_sec=_env_int(env, "WEBHOOK_TRADING_RULES_CACHE_TTL_SEC", 300),
        request_body_max_bytes=_env_int(env, "WEBHOOK_REQUEST_BODY_MAX_BYTES", 65536),
        per_strategy_rate_per_min=_env_int(env, "WEBHOOK_PER_STRATEGY_RATE_PER_MIN", 60),
        queue_age_alert_sec=_env_int(env, "WEBHOOK_QUEUE_AGE_ALERT_SEC", 30),
        worker_heartbeat_max_sec=_env_int(env, "WEBHOOK_WORKER_HEARTBEAT_MAX_SEC", 5),
        disk_free_min_mb=_env_int(env, "WEBHOOK_DISK_FREE_MIN_MB", 512),
        activity_retention_days=_env_int(env, "WEBHOOK_ACTIVITY_RETENTION_DAYS", 90),
        backup_interval_sec=_env_int(env, "WEBHOOK_BACKUP_INTERVAL_SEC", 3600),
        backup_dest=_env_str(env, "WEBHOOK_BACKUP_DEST", ""),
        hummingbot_timeout_sec=_env_float(env, "WEBHOOK_HUMMINGBOT_TIMEOUT_SEC", 15.0),
        reconcile_poll_sec=_env_float(env, "WEBHOOK_RECONCILE_POLL_SEC", 4.0),
        full_reconcile_sec=_env_float(env, "WEBHOOK_FULL_RECONCILE_SEC", 60.0),
        orphan_hl_flat_confirm_polls=_env_int(env, "WEBHOOK_ORPHAN_HL_FLAT_CONFIRM_POLLS", 3),
        orphan_hl_flat_confirm_sec=_env_float(env, "WEBHOOK_ORPHAN_HL_FLAT_CONFIRM_SEC", 120.0),
    )
