"""Tests for target_trend_series — the full per-bar Target Trend series used to
draw the indicator on the candles chart.

The series exposes the same ATR-banded SMA channel as target_trend() but for
every bar (sma_high / sma_low / per-bar trend) plus discrete flip signals.
target_trend() is derived from it, so the latest bar of the series must agree
with target_trend()'s scalar state (single source of truth).
"""

from __future__ import annotations

from condor.trading_agent.indicators import target_trend, target_trend_series

WARMUP = 400  # ATR(200) + SMA(200)


def _bars(*segments: tuple[int, float]) -> tuple[list[float], list[float], list[float]]:
    """Build flat OHLC segments: (count, price) pairs, oldest first."""
    highs: list[float] = []
    lows: list[float] = []
    closes: list[float] = []
    for count, price in segments:
        highs += [price] * count
        lows += [price] * count
        closes += [price] * count
    return highs, lows, closes


def test_insufficient_history_returns_none():
    h, l, c = _bars((WARMUP - 1, 100.0))
    assert target_trend_series(h, l, c) is None


def test_series_shape_and_trend_domain():
    h, l, c = _bars((420, 100.0), (30, 110.0))
    s = target_trend_series(h, l, c)
    assert s is not None
    n = len(c)
    assert len(s["sma_high"]) == n
    assert len(s["sma_low"]) == n
    assert len(s["trend"]) == n
    assert all(t in (-1, 0, 1) for t in s["trend"])
    # Channel lines materialize only after the 400-bar warm-up.
    assert s["sma_high"][0] is None
    assert s["sma_high"][-1] is not None
    assert s["sma_low"][-1] is not None
    # Bullish channel keeps the lower (support) band below the upper band.
    assert s["sma_low"][-1] < s["sma_high"][-1]


def test_flat_series_has_no_regime_and_no_signals():
    h, l, c = _bars((450, 100.0))
    s = target_trend_series(h, l, c)
    assert s is not None
    assert all(t == 0 for t in s["trend"])
    assert s["signals"] == []


def test_bull_cross_sets_last_trend_without_first_signal():
    h, l, c = _bars((420, 100.0), (30, 110.0))
    s = target_trend_series(h, l, c)
    assert s is not None
    assert s["trend"][-1] == 1
    # The first-ever flip emits no discrete signal (Pine na trend[1]).
    assert s["signals"] == []


def test_bear_flip_emits_sell_signal_at_flip_bar():
    h, l, c = _bars((420, 100.0), (29, 110.0), (1, 80.0))
    s = target_trend_series(h, l, c)
    assert s is not None
    assert s["trend"][-1] == -1
    assert len(s["signals"]) == 1
    sig = s["signals"][0]
    assert sig["type"] == "sell"
    assert sig["index"] == len(c) - 1
    # Sell markers ride the upper band.
    assert sig["price"] == s["sma_high"][sig["index"]]


def test_buy_flip_after_bear_emits_buy_signal():
    h, l, c = _bars((420, 100.0), (10, 80.0), (1, 120.0))
    s = target_trend_series(h, l, c)
    assert s is not None
    assert s["trend"][-1] == 1
    assert any(x["type"] == "buy" for x in s["signals"])
    buy = next(x for x in s["signals"] if x["type"] == "buy")
    assert buy["price"] == s["sma_low"][buy["index"]]


def test_last_bar_matches_scalar_target_trend():
    """The series' final bar must agree with the scalar target_trend()."""
    for segs in (
        ((450, 100.0),),
        ((420, 100.0), (30, 110.0)),
        ((420, 100.0), (29, 110.0), (1, 80.0)),
        ((420, 100.0), (10, 80.0), (1, 120.0)),
    ):
        h, l, c = _bars(*segs)
        scalar = target_trend(h, l, c)
        s = target_trend_series(h, l, c)
        assert scalar is not None and s is not None
        assert scalar["trend"] == s["trend"][-1]
        assert scalar["sma_high"] == s["sma_high"][-1]
        assert scalar["sma_low"] == s["sma_low"][-1]
        if scalar["trend"] == 1:
            assert scalar["band"] == s["sma_low"][-1]
        elif scalar["trend"] == -1:
            assert scalar["band"] == s["sma_high"][-1]
