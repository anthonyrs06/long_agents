"""Tests for backtest interval warmup and resolution validation."""

from __future__ import annotations

import time

from condor.backtest_intervals import (
    TT_WARMUP_BARS,
    bars_in_range,
    min_days_for_target_trend,
    validate_backtest_intervals,
    validate_backtest_warmup,
    validate_resolution_compatibility,
)


def test_min_days_for_1h_warmup():
    assert min_days_for_target_trend("1h") == 25


def test_rejects_1w_range_with_1h_strategy_when_tt_enabled():
    now = int(time.time())
    start = now - 7 * 86400
    end = now
    msg = validate_backtest_warmup(start, end, "1h", True)
    assert msg is not None
    assert "25 days" in msg
    assert bars_in_range(start, end, "1h") < TT_WARMUP_BARS


def test_allows_1m_range_with_1h_strategy_when_tt_enabled():
    now = int(time.time())
    start = now - 30 * 86400
    end = now
    assert validate_backtest_warmup(start, end, "1h", True) is None
    assert bars_in_range(start, end, "1h") >= TT_WARMUP_BARS


def test_rejects_simulation_coarser_than_strategy():
    assert "finer" in (validate_resolution_compatibility("15m", "1h") or "")
    assert validate_resolution_compatibility("15m", "1m") is None


def test_validate_backtest_intervals_combines_rules():
    now = int(time.time())
    start = now - 7 * 86400
    end = now
    assert validate_backtest_intervals(start, end, "1h", "1m", True) is not None
    assert validate_backtest_intervals(start, end, "15m", "1h", True) is not None
