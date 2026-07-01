from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Literal

from condor.web.hummingbot_client_helpers import (
    http_error_from_client,
    strip_deprecated_controller_fields,
    with_hummingbot_client_retry,
)
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field

from config_manager import get_config_manager
from condor.backtest_analysis import analyze_backtest, resolve_analysis_model
from condor.backtest_intervals import validate_backtest_intervals
from condor.backtest_store import get_backtest_store
from condor.web.auth import get_current_user
from condor.web.models import WebUser

logger = logging.getLogger(__name__)

router = APIRouter(tags=["backtesting"])


def _coerce_numeric_values(config: dict) -> dict:
    """Coerce string values that look numeric to int/float.

    Controller configs loaded from YAML sometimes store numbers as strings
    (e.g. "100" instead of 100). The backtesting engine does arithmetic on
    these values and will fail with 'int + str' errors if they aren't coerced.
    """
    out = {}
    for k, v in config.items():
        if isinstance(v, str):
            # Try int first, then float
            try:
                out[k] = int(v)
                continue
            except ValueError:
                pass
            try:
                out[k] = float(v)
                continue
            except ValueError:
                pass
        if isinstance(v, dict):
            v = _coerce_numeric_values(v)
        out[k] = v
    return out


class SubmitBacktestRequest(BaseModel):
    config_id: str
    start_time: int
    end_time: int
    backtesting_resolution: str = "1m"
    trade_cost: float = 0.0002
    maker_fee: float | None = None
    taker_fee: float | None = None
    entry_fee_type: Literal["maker", "taker"] = "taker"
    exit_fee_type: Literal["maker", "taker"] = "taker"
    config_overrides: dict[str, Any] = Field(default_factory=dict)


class AnalyzeBacktestRequest(BaseModel):
    pinned_task_id: str | None = None
    force: bool = False


def validate_backtest_window(start_time: int, end_time: int) -> None:
    """Reject date ranges that cannot return candle data."""
    if start_time >= end_time:
        raise HTTPException(
            status_code=400,
            detail="Backtest start date must be before the end date.",
        )
    now = int(time.time())
    if start_time > now:
        raise HTTPException(
            status_code=400,
            detail="Backtest start date is in the future. Choose a range in the past.",
        )
    if end_time > now + 300:
        raise HTTPException(
            status_code=400,
            detail="Backtest end date is in the future. Set the end date to today or earlier.",
        )


def resolve_trade_cost(
    trade_cost: float,
    maker_fee: float | None,
    taker_fee: float | None,
    entry_fee_type: Literal["maker", "taker"],
    exit_fee_type: Literal["maker", "taker"],
) -> float:
    """Map maker/taker legs to hummingbot's single per-leg trade_cost parameter."""
    if maker_fee is not None and taker_fee is not None:
        entry_rate = maker_fee if entry_fee_type == "maker" else taker_fee
        exit_rate = maker_fee if exit_fee_type == "maker" else taker_fee
        return (entry_rate + exit_rate) / 2
    return trade_cost


def _merge_backtest_config(
    saved_config: dict,
    overrides: dict[str, Any] | None,
    backtesting_resolution: str,
) -> tuple[dict, str]:
    """Merge controller overrides without coupling signal interval to simulation resolution."""
    merged = {**saved_config, **(overrides or {})}
    # Strip simulation-only keys from the controller config passed to hummingbot.
    merged.pop("backtesting_resolution", None)
    merged = strip_deprecated_controller_fields(merged)
    resolution = backtesting_resolution or "1m"
    return _coerce_numeric_values(merged), resolution


def _http_error_from_client(exc: Exception) -> HTTPException:
    return http_error_from_client(exc)


async def _get_controller_config_with_retry(
    cm,
    server_name: str,
    config_id: str,
) -> dict:
    config = await with_hummingbot_client_retry(
        cm,
        server_name,
        lambda c: c.controllers.get_controller_config(config_id),
    )
    if not config:
        raise HTTPException(status_code=404, detail=f"Config '{config_id}' not found")
    return config


def _persist_completed_task(store, server_name: str, task: dict[str, Any]) -> None:
    """Save a completed backtest task to local storage."""
    if task.get("status") != "completed":
        return
    task_id = task.get("task_id")
    if not task_id or not task.get("result"):
        return
    store.save_result(server_name, task_id, task)


async def _poll_and_persist_backtest(cm, store, server_name: str, task_id: str) -> None:
    """Background poll until task completes, then persist result locally."""
    for _ in range(300):
        await asyncio.sleep(2)
        try:
            client = await cm.get_client(server_name)
            task = await client.backtesting.get_task(task_id)
            if not isinstance(task, dict):
                continue
            status = task.get("status")
            if status == "completed":
                task.setdefault("task_id", task_id)
                _persist_completed_task(store, server_name, task)
                return
            if status in ("failed", "cancelled"):
                return
        except Exception:
            logger.debug("Backtest persist poll failed for %s", task_id, exc_info=True)


async def _load_backtest_task(cm, store, server_name: str, task_id: str) -> dict:
    """Load a backtest task from hummingbot-api or local store."""
    task: dict[str, Any] | None = None
    try:
        client = await cm.get_client(server_name)
        live = await client.backtesting.get_task(task_id)
        if isinstance(live, dict):
            task = live
    except Exception:
        task = None

    saved = store.get_result(task_id)
    if saved:
        if task:
            if saved.get("analysis"):
                task["analysis"] = saved["analysis"]
            if task.get("status") == "completed":
                _persist_completed_task(store, server_name, task)
                task["saved"] = True
        else:
            task = {**saved, "saved": True}
    elif isinstance(task, dict) and task.get("status") == "completed":
        _persist_completed_task(store, server_name, task)
        task["saved"] = True

    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    task.setdefault("task_id", task_id)
    return task


@router.post("/servers/{name}/backtesting/tasks")
async def submit_backtest_task(
    name: str,
    body: SubmitBacktestRequest,
    background_tasks: BackgroundTasks,
    user: WebUser = Depends(get_current_user),
):
    cm = get_config_manager()
    if not cm.has_server_access(user.id, name):
        raise HTTPException(status_code=403, detail="No access")

    validate_backtest_window(body.start_time, body.end_time)

    client = await cm.get_client(name)

    try:
        config = await _get_controller_config_with_retry(cm, name, body.config_id)
    except HTTPException:
        raise
    except Exception as exc:
        raise _http_error_from_client(exc) from exc

    merged_config, resolution = _merge_backtest_config(
        config,
        body.config_overrides,
        body.backtesting_resolution,
    )

    interval_error = validate_backtest_intervals(
        body.start_time,
        body.end_time,
        str(merged_config.get("interval", "15m")),
        resolution,
        merged_config.get("tt_enabled", True),
    )
    if interval_error:
        raise HTTPException(status_code=400, detail=interval_error)

    resolved_trade_cost = resolve_trade_cost(
        body.trade_cost,
        body.maker_fee,
        body.taker_fee,
        body.entry_fee_type,
        body.exit_fee_type,
    )

    try:
        result = await client.backtesting.submit_task(
            start_time=body.start_time,
            end_time=body.end_time,
            backtesting_resolution=resolution,
            trade_cost=resolved_trade_cost,
            config=merged_config,
        )
    except Exception as exc:
        raise _http_error_from_client(exc) from exc
    if isinstance(result, dict):
        result["fee_settings"] = {
            "trade_cost": resolved_trade_cost,
            "maker_fee": body.maker_fee,
            "taker_fee": body.taker_fee,
            "entry_fee_type": body.entry_fee_type,
            "exit_fee_type": body.exit_fee_type,
        }
        task_id = result.get("task_id")
        if task_id:
            store = get_backtest_store()
            background_tasks.add_task(
                _poll_and_persist_backtest,
                cm,
                store,
                name,
                task_id,
            )
    return result


@router.get("/servers/{name}/backtesting/tasks")
async def list_backtest_tasks(
    name: str,
    user: WebUser = Depends(get_current_user),
):
    cm = get_config_manager()
    if not cm.has_server_access(user.id, name):
        raise HTTPException(status_code=403, detail="No access")

    store = get_backtest_store()

    # Try to get live tasks from hummingbot-api
    try:
        client = await cm.get_client(name)
        live_tasks = await client.backtesting.list_tasks()
    except Exception:
        live_tasks = []

    # Merge with saved results
    live_ids = {t["task_id"] for t in live_tasks} if isinstance(live_tasks, list) else set()
    saved = store.list_results(name)

    # Add saved results that aren't in live tasks
    for entry in saved:
        if entry["task_id"] not in live_ids:
            live_tasks.append({
                "task_id": entry["task_id"],
                "status": "completed",
                "result": entry.get("result"),
                "config": entry.get("config"),
                "analysis": entry.get("analysis"),
                "saved": True,
            })

    # Persist and mark live completed tasks
    if isinstance(live_tasks, list):
        for task in live_tasks:
            tid = task.get("task_id", "")
            if task.get("status") == "completed" and task.get("result"):
                _persist_completed_task(store, name, task)
            if store.get_result(tid):
                task["saved"] = True

    return live_tasks


@router.get("/servers/{name}/backtesting/tasks/{task_id}")
async def get_backtest_task(
    name: str,
    task_id: str,
    user: WebUser = Depends(get_current_user),
):
    cm = get_config_manager()
    if not cm.has_server_access(user.id, name):
        raise HTTPException(status_code=403, detail="No access")

    store = get_backtest_store()
    return await _load_backtest_task(cm, store, name, task_id)


@router.post("/servers/{name}/backtesting/tasks/{task_id}/analyze")
async def analyze_backtest_task(
    name: str,
    task_id: str,
    body: AnalyzeBacktestRequest | None = None,
    user: WebUser = Depends(get_current_user),
):
    cm = get_config_manager()
    if not cm.has_server_access(user.id, name):
        raise HTTPException(status_code=403, detail="No access")

    store = get_backtest_store()
    task = await _load_backtest_task(cm, store, name, task_id)

    if task.get("status") != "completed":
        raise HTTPException(status_code=400, detail="Backtest must be completed before analysis")

    body = body or AnalyzeBacktestRequest()
    cached = task.get("analysis")
    if cached and isinstance(cached, dict) and cached.get("text") and not body.force:
        return cached

    pinned_task = None
    if body.pinned_task_id:
        try:
            pinned_task = await _load_backtest_task(cm, store, name, body.pinned_task_id)
        except HTTPException:
            pinned_task = None

    model_key = resolve_analysis_model(cm.get_user_preferences(user.id))
    try:
        analysis = await analyze_backtest(
            task,
            model_key=model_key,
            pinned_task=pinned_task,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Backtest analysis failed for task %s", task_id)
        raise HTTPException(status_code=502, detail=f"Analysis failed: {exc}") from exc

    merged_task = {**task, "analysis": analysis}
    store.save_analysis(name, task_id, analysis)
    return analysis


@router.delete("/servers/{name}/backtesting/tasks/{task_id}")
async def delete_backtest_task(
    name: str,
    task_id: str,
    user: WebUser = Depends(get_current_user),
):
    cm = get_config_manager()
    if not cm.has_server_access(user.id, name):
        raise HTTPException(status_code=403, detail="No access")

    store = get_backtest_store()
    store.delete_result(task_id)

    # Also try to delete from live
    try:
        client = await cm.get_client(name)
        return await client.backtesting.delete_task(task_id)
    except Exception:
        return {"deleted": True}


# ── Saved results endpoints ──


@router.get("/servers/{name}/backtesting/saved")
async def list_saved_results(
    name: str,
    user: WebUser = Depends(get_current_user),
):
    cm = get_config_manager()
    if not cm.has_server_access(user.id, name):
        raise HTTPException(status_code=403, detail="No access")

    store = get_backtest_store()
    return store.list_results(name)


@router.delete("/servers/{name}/backtesting/saved/{task_id}")
async def delete_saved_result(
    name: str,
    task_id: str,
    user: WebUser = Depends(get_current_user),
):
    cm = get_config_manager()
    if not cm.has_server_access(user.id, name):
        raise HTTPException(status_code=403, detail="No access")

    store = get_backtest_store()
    deleted = store.delete_result(task_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Saved result not found")
    return {"deleted": True}
