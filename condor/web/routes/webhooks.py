"""Public TradingView webhook ingress (secret auth, no JWT)."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request

from condor.webhook.runtime import build_entry_service
from condor.webhook.store import StrategyStore

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/tradingview/{strategy_id}")
async def tradingview_webhook(
    strategy_id: str,
    request: Request,
    secret: Optional[str] = Query(default=None),
    x_webhook_secret: Optional[str] = Header(default=None, alias="X-Webhook-Secret"),
):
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

    try:
        payload: Any = await request.json()
    except Exception:
        # TradingView sometimes sends text; try form/body as string JSON
        body = (await request.body()).decode("utf-8", errors="replace").strip()
        import json

        try:
            payload = json.loads(body) if body else {}
        except Exception:
            raise HTTPException(status_code=400, detail="invalid JSON body")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="alert body must be a JSON object")

    service = build_entry_service()
    result = await service.handle_alert(strategy, payload)

    if result.get("http_status") == 409:
        raise HTTPException(status_code=409, detail=result)
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result)
    if result.get("status") == "disabled":
        raise HTTPException(status_code=403, detail=result)

    return result
