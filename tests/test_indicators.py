"""Tests for pure TA indicator helpers used by the fable_btc_perp_brain routines."""

from __future__ import annotations

import math

import pytest

from condor.trading_agent.indicators import (
    adx,
    atr,
    bollinger_bandwidth,
    book_imbalance,
    choppiness,
    classify_regime,
    ema,
    momentum_pct,
    percentile_rank,
    realized_vol_pct,
    rsi,
    volume_aggression,
    vwap,
)


# ---------------------------------------------------------------- fixtures

def _uptrend(n: int = 60, start: float = 100.0, step: float = 1.0) -> list[float]:
    return [start + i * step for i in range(n)]


def _downtrend(n: int = 60, start: float = 200.0, step: float = 1.0) -> list[float]:
    return [start - i * step for i in range(n)]


def _chop(n: int = 60, base: float = 100.0, amp: float = 0.5) -> list[float]:
    return [base + (amp if i % 2 == 0 else -amp) for i in range(n)]


def _ohlc_from_closes(closes: list[float], spread: float = 0.5):
    highs = [c + spread for c in closes]
    lows = [c - spread for c in closes]
    return highs, lows, closes


# ---------------------------------------------------------------- RSI

def test_rsi_uptrend_high():
    assert rsi(_uptrend(), 14) > 70


def test_rsi_downtrend_low():
    assert rsi(_downtrend(), 14) < 30


def test_rsi_flat_is_50():
    assert rsi([100.0] * 30, 14) == pytest.approx(50.0)


def test_rsi_bounds():
    for closes in (_uptrend(), _downtrend(), _chop()):
        v = rsi(closes, 14)
        assert 0.0 <= v <= 100.0


def test_rsi_insufficient_data():
    assert rsi([100.0, 101.0], 14) is None


# ---------------------------------------------------------------- EMA

def test_ema_constant_series():
    assert ema([50.0] * 30, 9) == pytest.approx(50.0)


def test_ema_tracks_recent_values():
    closes = [100.0] * 30 + [110.0] * 10
    fast = ema(closes, 9)
    slow = ema(closes, 21)
    assert fast > slow  # fast EMA reacts quicker to the jump up


def test_ema_insufficient_data():
    assert ema([1.0, 2.0], 9) is None


# ---------------------------------------------------------------- ATR

def test_atr_constant_price_zero():
    closes = [100.0] * 30
    assert atr(closes, closes, closes, 14) == pytest.approx(0.0)


def test_atr_unit_range():
    closes = [100.0] * 30
    highs = [100.5] * 30
    lows = [99.5] * 30
    assert atr(highs, lows, closes, 14) == pytest.approx(1.0, abs=0.01)


def test_atr_insufficient_data():
    assert atr([1.0], [1.0], [1.0], 14) is None


# ---------------------------------------------------------------- ADX

def test_adx_trending_high():
    highs, lows, closes = _ohlc_from_closes(_uptrend())
    assert adx(highs, lows, closes, 14) > 25


def test_adx_choppy_low():
    highs, lows, closes = _ohlc_from_closes(_chop())
    assert adx(highs, lows, closes, 14) < 25


# ---------------------------------------------------------------- Choppiness

def test_choppiness_trend_low():
    highs, lows, closes = _ohlc_from_closes(_uptrend())
    assert choppiness(highs, lows, closes, 14) < 50


def test_choppiness_range_high():
    highs, lows, closes = _ohlc_from_closes(_chop())
    assert choppiness(highs, lows, closes, 14) > 60


# ---------------------------------------------------------------- Bollinger bandwidth

def test_bollinger_bandwidth_flat_zero():
    assert bollinger_bandwidth([100.0] * 30, 20) == pytest.approx(0.0)


def test_bollinger_bandwidth_positive_when_moving():
    assert bollinger_bandwidth(_uptrend(), 20) > 0


# ---------------------------------------------------------------- vol / momentum / vwap

def test_realized_vol_flat_zero():
    assert realized_vol_pct([100.0] * 30) == pytest.approx(0.0)


def test_realized_vol_choppy_positive():
    assert realized_vol_pct(_chop()) > 0


def test_momentum_pct():
    closes = [100.0] * 10 + [110.0]
    assert momentum_pct(closes, 10) == pytest.approx(10.0)


def test_momentum_insufficient():
    assert momentum_pct([100.0], 10) is None


def test_vwap_equal_volumes_is_mean_typical_price():
    highs = [101.0, 103.0]
    lows = [99.0, 101.0]
    closes = [100.0, 102.0]
    vols = [1.0, 1.0]
    assert vwap(highs, lows, closes, vols) == pytest.approx(101.0)


def test_vwap_zero_volume_returns_none():
    assert vwap([1.0], [1.0], [1.0], [0.0]) is None


# ---------------------------------------------------------------- book imbalance

def test_book_imbalance_bid_heavy():
    assert book_imbalance(bid_volume=90.0, ask_volume=10.0) == pytest.approx(0.8)


def test_book_imbalance_empty_book():
    assert book_imbalance(0.0, 0.0) == pytest.approx(0.0)


# ---------------------------------------------------------------- volume aggression

def test_volume_aggression_all_up_bars():
    opens = [100.0, 101.0, 102.0]
    closes = [101.0, 102.0, 103.0]
    vols = [1.0, 2.0, 3.0]
    assert volume_aggression(opens, closes, vols) == pytest.approx(1.0)


def test_volume_aggression_balanced():
    opens = [100.0, 101.0]
    closes = [101.0, 100.0]  # one up bar, one down bar
    vols = [2.0, 2.0]
    assert volume_aggression(opens, closes, vols) == pytest.approx(0.5)


def test_volume_aggression_no_volume():
    assert volume_aggression([100.0], [101.0], [0.0]) is None


# ---------------------------------------------------------------- percentile rank

def test_percentile_rank_max():
    assert percentile_rank([1.0, 2.0, 3.0, 4.0], 4.0) == pytest.approx(100.0)


def test_percentile_rank_min():
    assert percentile_rank([1.0, 2.0, 3.0, 4.0], 0.5) == pytest.approx(0.0)


def test_percentile_rank_middle():
    assert percentile_rank([1.0, 2.0, 3.0, 4.0], 2.5) == pytest.approx(50.0)


def test_percentile_rank_empty():
    assert percentile_rank([], 1.0) is None


# ---------------------------------------------------------------- regime classifier

def test_regime_trending_up():
    verdict, confidence = classify_regime(
        adx_value=35.0, chop_value=40.0, mom_short_pct=0.5, mom_long_pct=1.2, atr_pct=0.8,
    )
    assert verdict == "TRENDING_UP"
    assert 0.0 < confidence <= 1.0


def test_regime_trending_down():
    verdict, _ = classify_regime(
        adx_value=32.0, chop_value=42.0, mom_short_pct=-0.4, mom_long_pct=-1.0, atr_pct=0.7,
    )
    assert verdict == "TRENDING_DOWN"


def test_regime_chop_on_low_adx():
    verdict, _ = classify_regime(
        adx_value=12.0, chop_value=55.0, mom_short_pct=0.1, mom_long_pct=0.05, atr_pct=0.3,
    )
    assert verdict == "CHOP"


def test_regime_chop_on_high_choppiness():
    verdict, _ = classify_regime(
        adx_value=28.0, chop_value=70.0, mom_short_pct=0.3, mom_long_pct=0.2, atr_pct=0.5,
    )
    assert verdict == "CHOP"


def test_regime_volatile_no_trend_on_momentum_disagreement():
    verdict, _ = classify_regime(
        adx_value=30.0, chop_value=45.0, mom_short_pct=0.6, mom_long_pct=-0.8, atr_pct=2.5,
    )
    assert verdict == "VOLATILE_NO_TREND"


def test_regime_handles_missing_inputs():
    verdict, confidence = classify_regime(
        adx_value=None, chop_value=None, mom_short_pct=None, mom_long_pct=None, atr_pct=None,
    )
    assert verdict == "CHOP"  # conservative default: no data = no trade
    assert confidence == 0.0
