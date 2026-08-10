"""JWT-authenticated CRUD for TradingView webhook strategies."""

from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from condor.web.auth import get_current_user
from condor.web.models import WebUser
from condor.webhook.ledger import TradeLedger
from condor.webhook.models import OppositeSignalPolicy
from condor.webhook.runtime import apply_runtime_enrichment, enrich_strategies_runtime
from condor.webhook.store import StrategyStore

router = APIRouter(prefix="/webhook-strategies", tags=["webhook-strategies"])


def _store() -> StrategyStore:
    return StrategyStore()


def _public_base(request: Request) -> str:
    web_url = os.environ.get("WEB_URL", "").strip().rstrip("/")
    if web_url:
        return web_url
    return str(request.base_url).rstrip("/")


def _with_url(request: Request, strategy_dict: dict[str, Any]) -> dict[str, Any]:
    sid = strategy_dict["strategy_id"]
    base = f"{_public_base(request)}/api/v1/webhooks/tradingview/{sid}"
    strategy_dict["webhook_url"] = base
    secret = strategy_dict.get("secret")
    if secret:
        strategy_dict["webhook_url_with_secret"] = f"{base}?secret={secret}"
    return strategy_dict


class TrailingStopBody(BaseModel):
    activation_price: float = Field(..., gt=0)
    trailing_delta: float = Field(..., gt=0)


class ContextBody(BaseModel):
    heikin_ashi: bool = True
    target_trend: bool = True
    candles_raw: list[str] = Field(default_factory=lambda: ["1m", "5m", "15m"])
    order_book: bool = True
    funding: bool = True


class StrategyCreateBody(BaseModel):
    strategy_id: str
    name: str
    server: str
    connector_name: str
    trading_pair: str
    leverage: int = Field(default=10, ge=1)
    margin_quote: Optional[float] = Field(default=10, gt=0)
    # Legacy create payloads may still send notional_quote (position size).
    notional_quote: Optional[float] = Field(default=None, gt=0)
    take_profit: float
    stop_loss: float
    trailing_stop: TrailingStopBody
    time_limit_sec: Optional[int] = None
    on_opposite_signal: OppositeSignalPolicy = OppositeSignalPolicy.CLOSE_AND_FLIP
    max_open_positions: int = 1
    cooldown_sec: int = 300
    enabled: bool = True
    dry_run: bool = False
    account_name: str = "master_account"
    controller_id: Optional[str] = None
    context: Optional[ContextBody] = None


class StrategyUpdateBody(BaseModel):
    name: Optional[str] = None
    server: Optional[str] = None
    connector_name: Optional[str] = None
    trading_pair: Optional[str] = None
    leverage: Optional[int] = Field(default=None, ge=1)
    margin_quote: Optional[float] = Field(default=None, gt=0)
    notional_quote: Optional[float] = Field(default=None, gt=0)
    take_profit: Optional[float] = None
    stop_loss: Optional[float] = None
    trailing_stop: Optional[TrailingStopBody] = None
    time_limit_sec: Optional[int] = None
    on_opposite_signal: Optional[OppositeSignalPolicy] = None
    max_open_positions: Optional[int] = None
    cooldown_sec: Optional[int] = None
    enabled: Optional[bool] = None
    dry_run: Optional[bool] = None
    account_name: Optional[str] = None
    controller_id: Optional[str] = None
    context: Optional[ContextBody] = None


@router.get("")
async def list_strategies(
    request: Request,
    _user: WebUser = Depends(get_current_user),
):
    store = _store()
    ok, broken = store.list_with_errors()
    runtime = await enrich_strategies_runtime(ok)
    return {
        "strategies": [
            _with_url(
                request,
                apply_runtime_enrichment(
                    s.to_public_dict(include_secret_hint=True),
                    runtime.get(s.strategy_id),
                ),
            )
            for s in ok
        ],
        "broken": [
            {"strategy_id": b.strategy_id, "error": b.error}
            for b in broken
        ],
    }


@router.post("")
async def create_strategy(
    body: StrategyCreateBody,
    request: Request,
    _user: WebUser = Depends(get_current_user),
):
    store = _store()
    try:
        strategy, secret = store.create(body.model_dump(exclude_none=True))
    except FileExistsError:
        sid = body.strategy_id.strip()
        raise HTTPException(
            status_code=409,
            detail=(
                f"strategy_id '{sid}' already exists — open it to edit, "
                "or delete it first, then create again"
            ),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    runtime = await enrich_strategies_runtime([strategy])
    data = _with_url(
        request,
        apply_runtime_enrichment(
            strategy.to_public_dict(include_secret_hint=True),
            runtime.get(strategy.strategy_id),
        ),
    )
    data["secret"] = secret
    return data


@router.get("/{strategy_id}")
async def get_strategy(
    strategy_id: str,
    request: Request,
    _user: WebUser = Depends(get_current_user),
):
    store = _store()
    try:
        strategy = store.get(strategy_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="strategy not found")
    runtime = await enrich_strategies_runtime([strategy])
    return _with_url(
        request,
        apply_runtime_enrichment(
            strategy.to_public_dict(include_secret_hint=True),
            runtime.get(strategy.strategy_id),
        ),
    )


@router.put("/{strategy_id}")
async def update_strategy(
    strategy_id: str,
    body: StrategyUpdateBody,
    request: Request,
    _user: WebUser = Depends(get_current_user),
):
    store = _store()
    try:
        strategy = store.update(
            strategy_id,
            body.model_dump(exclude_none=True),
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="strategy not found")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    runtime = await enrich_strategies_runtime([strategy])
    return _with_url(
        request,
        apply_runtime_enrichment(
            strategy.to_public_dict(include_secret_hint=True),
            runtime.get(strategy.strategy_id),
        ),
    )


@router.post("/{strategy_id}/rotate-secret")
async def rotate_secret(
    strategy_id: str,
    request: Request,
    _user: WebUser = Depends(get_current_user),
):
    store = _store()
    try:
        strategy, secret = store.rotate_secret(strategy_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="strategy not found")
    runtime = await enrich_strategies_runtime([strategy])
    data = _with_url(
        request,
        apply_runtime_enrichment(
            strategy.to_public_dict(include_secret_hint=True),
            runtime.get(strategy.strategy_id),
        ),
    )
    data["secret"] = secret
    return data


@router.get("/{strategy_id}/trades")
async def list_strategy_trades(
    strategy_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    _user: WebUser = Depends(get_current_user),
):
    store = _store()
    if not store.exists(strategy_id):
        raise HTTPException(status_code=404, detail="strategy not found")
    events = TradeLedger().read_events(strategy_id, limit=limit)
    return {"strategy_id": strategy_id, "events": events}


@router.delete("/{strategy_id}")
async def delete_strategy(
    strategy_id: str,
    _user: WebUser = Depends(get_current_user),
):
    store = _store()
    try:
        store.delete(strategy_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="strategy not found")
    return {"deleted": True, "strategy_id": strategy_id}
