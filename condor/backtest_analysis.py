"""LLM-powered analysis of completed backtest results."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from condor.acp.client import ACPClient, ACP_COMMANDS
from condor.acp.pydantic_ai_client import PydanticAIClient, is_pydantic_ai_model

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an expert quantitative trading analyst reviewing a strategy backtest.

Write concise markdown with these sections:
## Executive Summary
## Performance Assessment
## Risk & Drawdown
## Trade Behavior
## Recommendations

Rules:
- Ground every claim in the provided data; do not invent metrics.
- Recommendations must be specific (parameter names, direction of change, rationale).
- Note when sample size is too small for strong conclusions.
- If compared to a pinned baseline, call out meaningful differences.
- Keep total length under 800 words unless the data is unusually complex.
"""

DEFAULT_ANALYSIS_MODEL = "claude-code"


def resolve_analysis_model(user_preferences: dict[str, Any] | None) -> str:
    """Pick the LLM used for backtest analysis."""
    env_model = os.environ.get("BACKTEST_ANALYSIS_MODEL", "").strip()
    if env_model:
        return env_model
    prefs = user_preferences or {}
    agent_llm = str(prefs.get("agent_llm") or "").strip()
    if agent_llm:
        return agent_llm
    return DEFAULT_ANALYSIS_MODEL


def _num(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    return default


def _normalize_close_type(value: Any) -> str:
    mapping = {
        1: "TIME_LIMIT",
        2: "STOP_LOSS",
        3: "TAKE_PROFIT",
        4: "EXPIRED",
        5: "EARLY_STOP",
        6: "TRAILING_STOP",
        7: "INSUFFICIENT_BALANCE",
        8: "FAILED",
        9: "COMPLETED",
        10: "POSITION_HOLD",
    }
    if isinstance(value, int):
        return mapping.get(value, str(value))
    if isinstance(value, str):
        cleaned = value.replace("CloseType.", "").upper()
        if cleaned.isdigit():
            return mapping.get(int(cleaned), cleaned)
        return cleaned
    return str(value or "")


def build_backtest_summary(task: dict[str, Any]) -> dict[str, Any]:
    """Compact, LLM-friendly summary of a completed backtest task."""
    config = task.get("config") if isinstance(task.get("config"), dict) else {}
    controller = config.get("config") if isinstance(config.get("config"), dict) else {}
    fee_settings = config.get("fee_settings") if isinstance(config.get("fee_settings"), dict) else {}

    raw_result = task.get("result") if isinstance(task.get("result"), dict) else {}
    metrics = raw_result.get("results") if isinstance(raw_result.get("results"), dict) else raw_result
    executors = raw_result.get("executors") if isinstance(raw_result.get("executors"), list) else []

    leverage = max(_num(controller.get("leverage"), 1), 1)
    total_quote = _num(controller.get("total_amount_quote"))
    margin_quote = total_quote / leverage if total_quote else 0

    closed_executors = [
        e for e in executors
        if isinstance(e, dict) and _num(e.get("close_timestamp")) > 0
    ]
    winners = [
        e for e in closed_executors
        if _num(e.get("net_pnl_quote")) > 0
    ]
    losers = [
        e for e in closed_executors
        if _num(e.get("net_pnl_quote")) < 0
    ]

    close_types: dict[str, int] = {}
    raw_close_types = metrics.get("close_types")
    if isinstance(raw_close_types, dict):
        for key, value in raw_close_types.items():
            label = _normalize_close_type(key)
            close_types[label] = close_types.get(label, 0) + int(value)

    sample_trades = []
    for ex in closed_executors[:8]:
        sample_trades.append({
            "side": ex.get("side"),
            "close_type": _normalize_close_type(ex.get("close_type")),
            "net_pnl_quote": round(_num(ex.get("net_pnl_quote")), 4),
            "entry_price": ex.get("config", {}).get("entry_price") if isinstance(ex.get("config"), dict) else None,
            "hold_seconds": max(
                0,
                int(_num(ex.get("close_timestamp")) - _num(ex.get("timestamp"))),
            ),
        })

    net_pnl_pct = _num(metrics.get("net_pnl"), _num(metrics.get("net_pnl_pct")))

    return {
        "task_id": task.get("task_id"),
        "config_id": controller.get("id") or config.get("config_id"),
        "controller_name": controller.get("controller_name"),
        "connector": controller.get("connector_name"),
        "trading_pair": controller.get("trading_pair"),
        "period": {
            "start_time": config.get("start_time"),
            "end_time": config.get("end_time"),
            "signal_interval": controller.get("interval"),
            "simulation_resolution": config.get("backtesting_resolution"),
        },
        "sizing": {
            "margin_quote": round(margin_quote, 2),
            "leverage": leverage,
            "notional_quote": round(total_quote, 2),
        },
        "strategy_params": {
            key: controller.get(key)
            for key in (
                "rsi_length",
                "rsi_long_threshold",
                "rsi_short_threshold",
                "tt_enabled",
                "tt_length",
                "tt_signal_mode",
                "tt_require_rsi",
                "interval",
                "stop_loss",
                "take_profit",
                "cooldown_time",
                "time_limit",
                "max_executors_per_side",
            )
            if controller.get(key) is not None
        },
        "fees": fee_settings or {"trade_cost": config.get("trade_cost")},
        "metrics": {
            "net_pnl_quote": round(_num(metrics.get("net_pnl_quote")), 4),
            "net_pnl_pct_on_notional": round(net_pnl_pct * 100, 4),
            "margin_return_pct": round(net_pnl_pct * leverage * 100, 4),
            "max_drawdown_usd": round(_num(metrics.get("max_drawdown_usd")), 4),
            "max_drawdown_pct": round(_num(metrics.get("max_drawdown_pct")) * 100, 4),
            "sharpe_ratio": round(_num(metrics.get("sharpe_ratio")), 4),
            "profit_factor": round(_num(metrics.get("profit_factor")), 4),
            "total_volume_quote": round(_num(metrics.get("total_volume")), 2),
            "total_fees_quote": round(_num(metrics.get("total_fees_quote", metrics.get("total_fees"))), 4),
            "total_executors": int(_num(metrics.get("total_executors"), len(executors))),
            "accuracy_long": round(_num(metrics.get("accuracy_long")) * 100, 2),
            "accuracy_short": round(_num(metrics.get("accuracy_short")) * 100, 2),
            "close_types": close_types,
        },
        "trade_stats": {
            "closed_trades": len(closed_executors),
            "winners": len(winners),
            "losers": len(losers),
            "win_rate_pct": round(len(winners) / len(closed_executors) * 100, 2) if closed_executors else 0,
            "avg_winner_quote": round(sum(_num(e.get("net_pnl_quote")) for e in winners) / len(winners), 4) if winners else 0,
            "avg_loser_quote": round(sum(_num(e.get("net_pnl_quote")) for e in losers) / len(losers), 4) if losers else 0,
            "sample_trades": sample_trades,
        },
    }


def build_analysis_prompt(
    summary: dict[str, Any],
    *,
    pinned_summary: dict[str, Any] | None = None,
) -> str:
    payload = {"backtest": summary}
    if pinned_summary:
        payload["pinned_baseline"] = pinned_summary
    return (
        "Analyze this backtest and provide recommendations.\n\n"
        f"```json\n{json.dumps(payload, indent=2, default=str)}\n```"
    )


async def _run_acp_analysis(agent_key: str, prompt: str) -> str:
    command = ACP_COMMANDS.get(agent_key, ACP_COMMANDS[DEFAULT_ANALYSIS_MODEL])
    client = ACPClient(command=command, mcp_servers=[])
    await client.start()
    try:
        full_prompt = f"{SYSTEM_PROMPT}\n\n---\n\n{prompt}"
        text = await client.prompt(full_prompt)
        if not text or not text.strip():
            raise RuntimeError("Analysis model returned an empty response")
        return text.strip()
    finally:
        await client.stop()


async def _run_pydantic_analysis(model_key: str, prompt: str) -> str:
    client = PydanticAIClient(model=model_key, mcp_servers=[])
    await client.start()
    try:
        full_prompt = f"{SYSTEM_PROMPT}\n\n---\n\n{prompt}"
        text = await client.prompt(full_prompt)
        if not text or not text.strip():
            raise RuntimeError("Analysis model returned an empty response")
        return text.strip()
    finally:
        await client.stop()


async def analyze_backtest(
    task: dict[str, Any],
    *,
    model_key: str,
    pinned_task: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run LLM analysis for a completed backtest task."""
    summary = build_backtest_summary(task)
    pinned_summary = build_backtest_summary(pinned_task) if pinned_task else None
    prompt = build_analysis_prompt(summary, pinned_summary=pinned_summary)

    logger.info("Running backtest analysis with model=%s task=%s", model_key, summary.get("task_id"))

    if is_pydantic_ai_model(model_key):
        analysis_text = await _run_pydantic_analysis(model_key, prompt)
    else:
        analysis_text = await _run_acp_analysis(model_key, prompt)

    return {
        "text": analysis_text,
        "model": model_key,
        "generated_at": int(time.time()),
        "summary": summary,
    }
