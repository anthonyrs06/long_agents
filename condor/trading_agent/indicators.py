"""Pure technical-analysis helpers for trading agent routines.

All functions operate on plain lists of floats (oldest first) and return
None when there is insufficient data — callers render "n/a" rather than
trading on garbage. No numpy/pandas dependency; candle counts are small.
"""

from __future__ import annotations

import math

__all__ = [
    "rsi",
    "ema",
    "atr",
    "adx",
    "choppiness",
    "bollinger_bandwidth",
    "realized_vol_pct",
    "momentum_pct",
    "vwap",
    "book_imbalance",
    "volume_aggression",
    "percentile_rank",
    "classify_regime",
]


def rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder RSI. Returns 50.0 for a perfectly flat series."""
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for prev, cur in zip(closes[:-1], closes[1:]):
        delta = cur - prev
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for g, l in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def ema(values: list[float], period: int) -> float | None:
    """Exponential moving average, seeded with the SMA of the first `period` values."""
    if len(values) < period:
        return None
    k = 2.0 / (period + 1)
    e = sum(values[:period]) / period
    for v in values[period:]:
        e = v * k + e * (1 - k)
    return e


def _true_ranges(highs: list[float], lows: list[float], closes: list[float]) -> list[float]:
    trs = []
    for i in range(1, len(closes)):
        trs.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
    return trs


def atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float | None:
    """Wilder Average True Range."""
    if len(closes) < period + 1:
        return None
    trs = _true_ranges(highs, lows, closes)
    a = sum(trs[:period]) / period
    for tr in trs[period:]:
        a = (a * (period - 1) + tr) / period
    return a


def adx(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float | None:
    """Wilder ADX (trend strength, 0-100)."""
    if len(closes) < 2 * period + 1:
        return None
    plus_dm, minus_dm = [], []
    for i in range(1, len(closes)):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
    trs = _true_ranges(highs, lows, closes)

    sm_tr = sum(trs[:period])
    sm_plus = sum(plus_dm[:period])
    sm_minus = sum(minus_dm[:period])

    dxs = []
    for i in range(period, len(trs)):
        sm_tr = sm_tr - sm_tr / period + trs[i]
        sm_plus = sm_plus - sm_plus / period + plus_dm[i]
        sm_minus = sm_minus - sm_minus / period + minus_dm[i]
        if sm_tr == 0:
            dxs.append(0.0)
            continue
        plus_di = 100.0 * sm_plus / sm_tr
        minus_di = 100.0 * sm_minus / sm_tr
        di_sum = plus_di + minus_di
        dxs.append(100.0 * abs(plus_di - minus_di) / di_sum if di_sum else 0.0)

    if len(dxs) < period:
        return None
    a = sum(dxs[:period]) / period
    for dx in dxs[period:]:
        a = (a * (period - 1) + dx) / period
    return a


def choppiness(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float | None:
    """Choppiness Index over the last `period` bars (100 = pure chop, 0 = pure trend)."""
    if len(closes) < period + 1:
        return None
    trs = _true_ranges(highs, lows, closes)[-period:]
    hh = max(highs[-period:])
    ll = min(lows[-period:])
    rng = hh - ll
    tr_sum = sum(trs)
    if rng <= 0 or tr_sum <= 0:
        return 100.0  # zero range = no movement = chop
    return 100.0 * math.log10(tr_sum / rng) / math.log10(period)


def bollinger_bandwidth(closes: list[float], period: int = 20, num_std: float = 2.0) -> float | None:
    """Bollinger bandwidth: (upper - lower) / middle over the last `period` closes."""
    if len(closes) < period:
        return None
    window = closes[-period:]
    mid = sum(window) / period
    if mid == 0:
        return None
    var = sum((c - mid) ** 2 for c in window) / period
    std = math.sqrt(var)
    return (2 * num_std * std) / mid


def realized_vol_pct(closes: list[float]) -> float | None:
    """Population stdev of per-bar percentage returns."""
    if len(closes) < 3:
        return None
    rets = [(b / a - 1.0) * 100.0 for a, b in zip(closes[:-1], closes[1:]) if a]
    if not rets:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var)


def momentum_pct(closes: list[float], bars: int) -> float | None:
    """Percentage change over the last `bars` bars."""
    if len(closes) < bars + 1:
        return None
    ref = closes[-1 - bars]
    if not ref:
        return None
    return (closes[-1] / ref - 1.0) * 100.0


def vwap(highs: list[float], lows: list[float], closes: list[float], volumes: list[float]) -> float | None:
    """Volume-weighted average price using typical price (H+L+C)/3."""
    total_vol = sum(volumes)
    if total_vol <= 0:
        return None
    num = sum(((h + l + c) / 3.0) * v for h, l, c, v in zip(highs, lows, closes, volumes))
    return num / total_vol


def book_imbalance(bid_volume: float, ask_volume: float) -> float:
    """(bid - ask) / (bid + ask) in [-1, 1]; 0.0 for an empty book."""
    total = bid_volume + ask_volume
    if total <= 0:
        return 0.0
    return (bid_volume - ask_volume) / total


def volume_aggression(opens: list[float], closes: list[float], volumes: list[float]) -> float | None:
    """Share of volume traded on up-close bars, in [0, 1].

    Proxy for buy/sell aggression when a public trade tape is unavailable:
    > 0.5 = buyers dominating, < 0.5 = sellers dominating.
    """
    up_vol = down_vol = 0.0
    for o, c, v in zip(opens, closes, volumes):
        if c > o:
            up_vol += v
        elif c < o:
            down_vol += v
    total = up_vol + down_vol
    if total <= 0:
        return None
    return up_vol / total


def percentile_rank(series: list[float], value: float) -> float | None:
    """Percentage of values in `series` that are <= `value` (0-100)."""
    if not series:
        return None
    below = sum(1 for s in series if s <= value)
    return 100.0 * below / len(series)


# Regime thresholds (15m timeframe defaults; tuned during paper trading)
ADX_TREND_MIN = 25.0
ADX_CHOP_MAX = 20.0
CHOP_INDEX_CHOP_MIN = 61.8
CHOP_INDEX_TREND_MAX = 50.0


def classify_regime(
    adx_value: float | None,
    chop_value: float | None,
    mom_short_pct: float | None,
    mom_long_pct: float | None,
    atr_pct: float | None,
) -> tuple[str, float]:
    """Classify market regime for the chop gate.

    Returns (verdict, confidence) where verdict is one of:
    TRENDING_UP | TRENDING_DOWN | CHOP | VOLATILE_NO_TREND

    Conservative by design: missing data or ambiguity resolves to CHOP
    (the agent's no-trade state).
    """
    inputs = (adx_value, chop_value, mom_short_pct, mom_long_pct)
    if any(v is None for v in inputs):
        return "CHOP", 0.0

    if adx_value < ADX_CHOP_MAX or chop_value >= CHOP_INDEX_CHOP_MIN:
        confidence = min(1.0, max(
            (ADX_CHOP_MAX - adx_value) / ADX_CHOP_MAX if adx_value < ADX_CHOP_MAX else 0.0,
            (chop_value - CHOP_INDEX_CHOP_MIN) / (100.0 - CHOP_INDEX_CHOP_MIN)
            if chop_value >= CHOP_INDEX_CHOP_MIN else 0.0,
        ))
        return "CHOP", round(confidence, 2)

    momenta_agree = mom_short_pct * mom_long_pct > 0
    if not momenta_agree:
        return "VOLATILE_NO_TREND", 0.5

    if adx_value >= ADX_TREND_MIN and chop_value <= CHOP_INDEX_TREND_MAX:
        direction = "TRENDING_UP" if mom_short_pct > 0 else "TRENDING_DOWN"
        confidence = min(1.0, 0.5 * min(adx_value / 50.0, 1.0)
                         + 0.5 * (CHOP_INDEX_TREND_MAX - chop_value) / CHOP_INDEX_TREND_MAX)
        return direction, round(max(confidence, 0.05), 2)

    # Weak/ambiguous trend (ADX 20-25 or chop 50-61.8): stay out
    return "CHOP", 0.3
