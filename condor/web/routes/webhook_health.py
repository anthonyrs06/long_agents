"""Public webhook liveness and readiness probes (no JWT)."""

from __future__ import annotations

import os
import time
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from condor.webhook.config import load_webhook_settings
from condor.webhook.repository import get_webhook_repository

router = APIRouter(prefix="/webhooks/health", tags=["webhook-health"])


def _sqlite_writable_and_ok(repo: Any) -> bool:
    try:
        if not repo.integrity_ok():
            return False
        repo.set_runtime("_health_probe", str(time.time()))
        return True
    except Exception:
        return False


def _heartbeat_ok(repo: Any, *, max_age_sec: int, legacy: bool) -> bool:
    if legacy:
        return True
    raw = repo.get_runtime("worker_heartbeat")
    if raw is None:
        return False
    try:
        age = time.time() - float(raw)
    except (TypeError, ValueError):
        return False
    return age <= float(max_age_sec)


def _reconcile_ok(repo: Any, *, legacy: bool) -> bool:
    if legacy:
        return True
    return repo.get_runtime("reconcile_complete") == "1"


@router.get("/live")
async def health_live():
    return {"status": "ok"}


@router.get("/ready")
async def health_ready():
    settings = load_webhook_settings()
    legacy = settings.execution_mode == "legacy"
    repo = get_webhook_repository()

    sqlite_ok = _sqlite_writable_and_ok(repo)
    worker_ok = _heartbeat_ok(
        repo, max_age_sec=settings.worker_heartbeat_max_sec, legacy=legacy
    )
    reconcile_ok = _reconcile_ok(repo, legacy=legacy)
    web_url = os.environ.get("WEB_URL", "").strip()
    web_url_present = bool(web_url)

    checks = {
        "sqlite": sqlite_ok,
        "worker_heartbeat": worker_ok,
        "reconcile_complete": reconcile_ok,
        "web_url": web_url_present,
    }
    reasons: list[str] = []
    if not sqlite_ok:
        reasons.append("sqlite")
    if not worker_ok:
        reasons.append("worker_heartbeat")
    if not reconcile_ok:
        reasons.append("reconcile_complete")
    # WEB_URL is optional for readiness; still reported in checks.

    required_failed = [r for r in reasons if r != "web_url"]
    if required_failed:
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "checks": checks,
                "reasons": required_failed,
            },
        )
    return {
        "status": "ok",
        "checks": checks,
        "reasons": [],
    }
