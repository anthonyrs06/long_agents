"""Public TradingView webhook ingress (secret auth, no JWT)."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from condor.webhook.config import load_webhook_settings
from condor.webhook.idempotency import IdempotencyStore
from condor.webhook.models import WebhookStrategy
from condor.webhook.parse import ParseError, parse_tradingview_alert
from condor.webhook.repository import get_webhook_repository
from condor.webhook.runtime import build_entry_service
from condor.webhook.store import StrategyStore

log = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

# Per-strategy sliding window for rate limiting (in-process).
_rate_buckets: dict[str, list[float]] = {}


def _strategy_snapshot(strategy: WebhookStrategy) -> dict[str, Any]:
    return {
        "strategy_id": strategy.strategy_id,
        "name": strategy.name,
        "server": strategy.server,
        "connector_name": strategy.connector_name,
        "trading_pair": strategy.trading_pair,
        "leverage": strategy.leverage,
        "margin_quote": strategy.margin_quote,
        "take_profit": strategy.take_profit,
        "stop_loss": strategy.stop_loss,
        "trailing_stop": {
            "activation_price": strategy.trailing_stop.activation_price,
            "trailing_delta": strategy.trailing_stop.trailing_delta,
        },
        "controller_id": strategy.controller_id,
        "time_limit_sec": strategy.time_limit_sec,
        "on_opposite_signal": str(strategy.on_opposite_signal.value
                                  if hasattr(strategy.on_opposite_signal, "value")
                                  else strategy.on_opposite_signal),
        "max_open_positions": strategy.max_open_positions,
        "cooldown_sec": strategy.cooldown_sec,
        "chart_interval": strategy.chart_interval,
        "enabled": strategy.enabled,
        "dry_run": strategy.dry_run,
        "account_name": strategy.account_name,
    }


def _check_rate_limit(strategy_id: str, *, limit_per_min: int, now: float) -> None:
    window_start = now - 60.0
    bucket = [t for t in _rate_buckets.get(strategy_id, []) if t >= window_start]
    if len(bucket) >= limit_per_min:
        _rate_buckets[strategy_id] = bucket
        raise HTTPException(
            status_code=429,
            detail={"error": "rate_limited", "strategy_id": strategy_id},
        )
    bucket.append(now)
    _rate_buckets[strategy_id] = bucket


async def _read_json_object(request: Request, *, max_bytes: int) -> dict[str, Any]:
    body = await request.body()
    if len(body) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail={"error": "payload_too_large", "max_bytes": max_bytes},
        )
    if not body:
        raise HTTPException(status_code=400, detail="invalid JSON body")
    try:
        payload: Any = json.loads(body.decode("utf-8"))
    except Exception:
        # TradingView sometimes sends text; try decode as string JSON
        text = body.decode("utf-8", errors="replace").strip()
        try:
            payload = json.loads(text) if text else {}
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="alert body must be a JSON object")
    return payload


@router.post("/tradingview/{strategy_id}")
async def tradingview_webhook(
    strategy_id: str,
    request: Request,
    secret: Optional[str] = Query(default=None),
    x_webhook_secret: Optional[str] = Header(default=None, alias="X-Webhook-Secret"),
):
    settings = load_webhook_settings()
    provided = x_webhook_secret or secret
    if not provided:
        raise HTTPException(status_code=401, detail="missing webhook secret")

    store = StrategyStore()
    try:
        strategy = store.authenticate(strategy_id, provided)
    except KeyError:
        raise HTTPException(status_code=404, detail="strategy not found")
    except PermissionError:
        raise HTTPException(status_code=401, detail="invalid webhook secret")

    # Body size enforced before durable inbox write.
    payload = await _read_json_object(request, max_bytes=settings.request_body_max_bytes)

    import time

    _check_rate_limit(
        strategy.strategy_id,
        limit_per_min=settings.per_strategy_rate_per_min,
        now=time.time(),
    )

    if not strategy.enabled:
        raise HTTPException(
            status_code=403,
            detail={"status": "disabled", "strategy_id": strategy.strategy_id},
        )

    try:
        alert = parse_tradingview_alert(payload)
    except ParseError as e:
        raise HTTPException(status_code=400, detail={"status": "error", "error": str(e)})

    # Rollback-compatible path: execute synchronously like the original implementation.
    if settings.execution_mode == "legacy":
        service = build_entry_service()
        result = await service.handle_alert(strategy, payload)
        if result.get("http_status") == 409:
            raise HTTPException(status_code=409, detail=result)
        if result.get("status") == "error":
            raise HTTPException(status_code=400, detail=result)
        if result.get("status") == "disabled":
            raise HTTPException(status_code=403, detail=result)
        return result

    # Durable accept path (shadow / live): 202 after atomic insert.
    idem_key = IdempotencyStore.make_key(strategy.strategy_id, alert.alert_id, payload)
    repo = get_webhook_repository()
    accepted = repo.accept_alert(
        strategy_id=strategy.strategy_id,
        idempotency_key=idem_key,
        strategy_snapshot=_strategy_snapshot(strategy),
        payload=payload,
    )
    # Wake worker if present on app state.
    wake = getattr(request.app.state, "webhook_wake", None)
    if wake is not None:
        try:
            wake.set()
        except Exception:
            log.debug("webhook wake failed", exc_info=True)

    return JSONResponse(
        status_code=202,
        content={
            "status": "accepted",
            "request_id": accepted.request_id,
            "duplicate": accepted.duplicate,
            "accepted_at": accepted.accepted_at,
            "strategy_id": strategy.strategy_id,
            "execution_mode": settings.execution_mode,
        },
    )
