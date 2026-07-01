"""Interval math and warmup validation for TT + RSI backtests."""

from __future__ import annotations

import math

# Matches min_target_trend_bars(10) in hummingbot-api target_trend.py
# (400-bar ATR(200)+SMA(200) warmup + 200-bar RMA convergence buffer)
TT_WARMUP_BARS = 600

INTERVAL_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
}


def interval_to_seconds(interval: str) -> int | None:
    return INTERVAL_SECONDS.get(interval)


def bars_in_range(start_ts: int, end_ts: int, interval: str) -> int:
    seconds = interval_to_seconds(interval)
    if not seconds or end_ts <= start_ts:
        return 0
    return (end_ts - start_ts) // seconds


def min_days_for_target_trend(interval: str) -> int:
    seconds = interval_to_seconds(interval)
    if not seconds:
        return 0
    return math.ceil((TT_WARMUP_BARS * seconds) / 86400)


def days_in_range(start_ts: int, end_ts: int) -> int:
    if end_ts <= start_ts:
        return 0
    return max(1, math.ceil((end_ts - start_ts) / 86400))


def _coerce_bool(value: object, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return default


def validate_resolution_compatibility(
    strategy_interval: str,
    simulation_resolution: str,
) -> str | None:
    strategy_seconds = interval_to_seconds(strategy_interval)
    sim_seconds = interval_to_seconds(simulation_resolution)
    if strategy_seconds is None or sim_seconds is None:
        return "Unsupported interval. Use 1m, 5m, 15m, or 1h."
    if sim_seconds > strategy_seconds:
        return "Simulation must be finer than strategy timeframe (use 1m)."
    return None


def validate_backtest_warmup(
    start_ts: int,
    end_ts: int,
    interval: str,
    tt_enabled: bool,
) -> str | None:
    if not tt_enabled:
        return None
    bars = bars_in_range(start_ts, end_ts, interval)
    if bars < TT_WARMUP_BARS:
        have_days = days_in_range(start_ts, end_ts)
        need_days = min_days_for_target_trend(interval)
        return (
            f"{interval} strategy needs at least {need_days} days for Target Trend warmup "
            f"(you have {have_days} days, ~{bars} bars)."
        )
    return None


def validate_backtest_intervals(
    start_ts: int,
    end_ts: int,
    strategy_interval: str,
    simulation_resolution: str,
    tt_enabled: object = True,
) -> str | None:
    """Return the first validation error, or None when the combo is valid."""
    resolution_error = validate_resolution_compatibility(
        strategy_interval,
        simulation_resolution,
    )
    if resolution_error:
        return resolution_error
    return validate_backtest_warmup(
        start_ts,
        end_ts,
        strategy_interval,
        _coerce_bool(tt_enabled, default=True),
    )
