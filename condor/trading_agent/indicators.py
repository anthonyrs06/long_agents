"""Pure technical-analysis helpers for trading agent routines.

All functions operate on plain lists of floats (oldest first) and return
None when there is insufficient data — callers render "n/a" rather than
trading on garbage. No numpy/pandas dependency; candle counts are small.
"""

from __future__ import annotations

import math

__all__ = [
    "heikin_ashi",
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
    "target_trend",
    "target_trend_series",
    "target_trend_flip_proximity",
    "drop_unconfirmed_candle",
    "TT_MIN_BARS",
]


def heikin_ashi(
    opens: list[float],
    highs: list[float],
    lows: list[float],
    closes: list[float],
) -> tuple[list[float], list[float], list[float], list[float]]:
    """Transform regular OHLC series into Heikin Ashi series.

    Standard recursion (matches TradingView / Pine and the frontend
    ``toHeikinAshi`` — shared test fixtures keep them provably identical):
        haClose = (open + high + low + close) / 4
        haOpen  = (prevHaOpen + prevHaClose) / 2   (first bar: (open+close)/2)
        haHigh  = max(high, haOpen, haClose)
        haLow   = min(low, haOpen, haClose)

    HA bar N depends on HA bar N-1, so always transform the full series from
    the earliest bar. Returns (ha_opens, ha_highs, ha_lows, ha_closes).
    """
    ha_o: list[float] = []
    ha_h: list[float] = []
    ha_l: list[float] = []
    ha_c: list[float] = []
    for i in range(len(closes)):
        ha_close = (opens[i] + highs[i] + lows[i] + closes[i]) / 4.0
        ha_open = (
            (opens[i] + closes[i]) / 2.0 if i == 0 else (ha_o[-1] + ha_c[-1]) / 2.0
        )
        ha_o.append(ha_open)
        ha_h.append(max(highs[i], ha_open, ha_close))
        ha_l.append(min(lows[i], ha_open, ha_close))
        ha_c.append(ha_close)
    return ha_o, ha_h, ha_l, ha_c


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


# ---------------------------------------------------------------------------
# Target Trend (Big Beluga) — pure-python port of hummingbot-api's
# bots/controllers/directional_trading/target_trend.py (Pine Script v5).
# ---------------------------------------------------------------------------

_TT_ATR_LENGTH = 200
_TT_ATR_SMOOTH = 200
_TT_ATR_SCALE = 0.8

# Minimum confirmed bars before the band channel has a value
TT_MIN_BARS = _TT_ATR_LENGTH + _TT_ATR_SMOOTH


def target_trend_series(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    length: int = 10,
) -> dict | None:
    """Full per-bar Target Trend series from OHLC (oldest first).

    Same Pine v5 semantics as :func:`target_trend` but returns the whole
    channel so the indicator can be drawn on a chart. Returns None when
    history < TT_MIN_BARS, else a dict:
        sma_high / sma_low: list[float | None] channel lines per bar
            (None until the 400-bar warm-up fills)
        band: list[float | None] half-channel width per bar
        trend: list[int] per-bar state — 1 bullish / -1 bearish / 0 no regime
        signals: list[dict] discrete flips (excluding the first-ever flip):
            {"index": i, "type": "buy" | "sell", "price": band line at i}
        last_signal_up / last_signal_dn: flip signal fired on the latest bar
        flip_index: index of the most recent trend flip (None if never)
        trend_state: internal Pine state (1.0 bull / 0.0 bear / None) for the
            latest bar — used to derive the scalar summary
    """
    n = len(closes)
    if n < TT_MIN_BARS or len(highs) != n or len(lows) != n:
        return None

    # True range with Pine's first-bar convention (high - low on bar 0)
    trs = [highs[0] - lows[0]]
    trs += _true_ranges(highs, lows, closes)

    # RMA ATR(200), na until the window fills
    atr_series: list[float | None] = [None] * n
    alpha = 1.0 / _TT_ATR_LENGTH
    rma = trs[0]
    for i in range(1, n):
        rma = rma + (trs[i] - rma) * alpha
        if i >= _TT_ATR_LENGTH - 1:
            atr_series[i] = rma

    # band = sma(atr, 200) * 0.8 — needs 200 non-na ATR values
    band_series: list[float | None] = [None] * n
    window_sum = 0.0
    window_count = 0
    for i in range(n):
        a = atr_series[i]
        if a is None:
            continue
        window_sum += a
        window_count += 1
        if window_count > _TT_ATR_SMOOTH:
            old = atr_series[i - _TT_ATR_SMOOTH]
            window_sum -= old  # type: ignore[operator]
            window_count -= 1
        if window_count == _TT_ATR_SMOOTH:
            band_series[i] = (window_sum / _TT_ATR_SMOOTH) * _TT_ATR_SCALE

    # Channel lines: SMA(length) of highs/lows shifted by the band
    sma_high: list[float | None] = [None] * n
    sma_low: list[float | None] = [None] * n
    for i in range(length - 1, n):
        b = band_series[i]
        if b is None:
            continue
        sma_high[i] = sum(highs[i - length + 1 : i + 1]) / length + b
        sma_low[i] = sum(lows[i - length + 1 : i + 1]) / length - b

    # Trend state machine: na until the first cross; first flip = no signal
    trend: float | None = None
    trend_per_bar: list[int] = [0] * n
    flip_index: int | None = None
    signals: list[dict] = []
    last_signal_up = False
    last_signal_dn = False
    for i in range(1, n):
        if sma_high[i] is None or sma_high[i - 1] is None:
            trend_per_bar[i] = 0 if trend is None else (1 if trend == 1.0 else -1)
            continue
        cross_up = closes[i] > sma_high[i] and closes[i - 1] <= sma_high[i - 1]
        cross_dn = closes[i] < sma_low[i] and closes[i - 1] >= sma_low[i - 1]

        signal_up = False
        signal_dn = False
        if cross_up:
            signal_up = trend == 0.0
            if trend != 1.0:
                flip_index = i
                if signal_up:
                    signals.append({"index": i, "type": "buy", "price": sma_low[i]})
            trend = 1.0
        elif cross_dn:
            signal_dn = trend == 1.0
            if trend != 0.0:
                flip_index = i
                if signal_dn:
                    signals.append({"index": i, "type": "sell", "price": sma_high[i]})
            trend = 0.0

        trend_per_bar[i] = 0 if trend is None else (1 if trend == 1.0 else -1)

        if i == n - 1:
            last_signal_up = signal_up
            last_signal_dn = signal_dn

    return {
        "sma_high": sma_high,
        "sma_low": sma_low,
        "band": band_series,
        "trend": trend_per_bar,
        "signals": signals,
        "last_signal_up": last_signal_up,
        "last_signal_dn": last_signal_dn,
        "flip_index": flip_index,
        "trend_state": trend,
    }


def target_trend(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    length: int = 10,
) -> dict | None:
    """Latest Target Trend state from OHLC series (oldest first).

    Pine semantics preserved from the reference port: ATR is an RMA
    (alpha=1/200) treated as na until the window fills, the band is
    sma(atr, 200) * 0.8, trend is undefined until the first cross, and the
    first-ever flip emits no signal. Derived from :func:`target_trend_series`.

    Returns None when history < TT_MIN_BARS, else a dict:
        trend: 1 bullish / -1 bearish / 0 no regime yet
        bars_since_flip: bars since the trend last flipped (0 = this bar),
            None when trend == 0
        band: active band line (sma_low when bullish, sma_high when bearish),
            None when trend == 0
        close_vs_band_pct: signed distance from close to band, % of band
        signal_up / signal_dn: flip signal fired on the latest bar
        sma_high / sma_low: current channel lines
        close: latest close
    """
    s = target_trend_series(highs, lows, closes, length)
    if s is None:
        return None

    n = len(closes)
    sma_high = s["sma_high"]
    sma_low = s["sma_low"]
    trend_state = s["trend_state"]

    if trend_state is None:
        result_trend = 0
        band = None
        bars_since_flip = None
        close_vs_band_pct = None
    else:
        result_trend = 1 if trend_state == 1.0 else -1
        band = sma_low[-1] if result_trend == 1 else sma_high[-1]
        flip_index = s["flip_index"]
        bars_since_flip = (n - 1 - flip_index) if flip_index is not None else None
        close_vs_band_pct = (
            (closes[-1] - band) / band * 100.0 if band else None
        )

    return {
        "trend": result_trend,
        "bars_since_flip": bars_since_flip,
        "band": band,
        "close_vs_band_pct": close_vs_band_pct,
        "signal_up": s["last_signal_up"],
        "signal_dn": s["last_signal_dn"],
        "sma_high": sma_high[-1],
        "sma_low": sma_low[-1],
        "close": closes[-1],
    }


def target_trend_flip_proximity(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    live_price: float,
    length: int = 10,
    lookback: int = 3,
) -> dict | None:
    """Lead-up-to-flip read: how close ``live_price`` is to flipping the trend.

    The Target Trend regime flips when a confirmed close crosses the opposite
    channel line (``close > sma_high`` -> bullish, ``close < sma_low`` ->
    bearish). Within a forming bar those lines are fixed reference levels, so
    ``live_price`` vs the relevant line is a clean "distance to flip". This is
    advisory/provisional: a live cross can un-cross before the bar confirms.

    Returns None when history < TT_MIN_BARS (or channel not yet warmed), else:
        trend: current confirmed trend (1 bull / -1 bear / 0 no regime)
        expected_flip_dir: "buy" | "sell" -- which way a confirmed cross flips
        trigger_line: the channel line a flip must cross
        live_dist_pct: signed distance of live_price to trigger_line, % of line
            (>0 means live_price is above the line)
        provisional_cross: bool -- live_price has crossed the trigger in the
            flip direction this (unconfirmed) bar
        approach_velocity_pct: average per-bar reduction in |distance to the
            trigger line| over the last ``lookback`` confirmed bars
            (>0 = closing in on the flip, <0 = pulling away); None if unknown
    """
    s = target_trend_series(highs, lows, closes, length)
    if s is None:
        return None
    sma_high = s["sma_high"]
    sma_low = s["sma_low"]
    trend = s["trend"]
    hi = sma_high[-1]
    lo = sma_low[-1]
    if hi is None or lo is None:
        return None

    cur = trend[-1]
    if cur == 1:  # bullish -> watch for a SELL flip (close below sma_low)
        trigger, expected = lo, "sell"
    elif cur == -1:  # bearish -> watch for a BUY flip (close above sma_high)
        trigger, expected = hi, "buy"
    else:  # no regime yet -> watch the nearer boundary
        if abs(live_price - hi) <= abs(live_price - lo):
            trigger, expected = hi, "buy"
        else:
            trigger, expected = lo, "sell"

    live_dist_pct = (live_price - trigger) / trigger * 100.0 if trigger else None
    provisional_cross = (
        live_price > trigger if expected == "buy" else live_price < trigger
    )

    # Velocity: is the confirmed close closing in on the trigger line?
    line = sma_high if expected == "buy" else sma_low
    approach_velocity_pct: float | None = None
    j = len(closes) - 1
    k = j - lookback
    if k >= 0 and line[j] and line[k]:
        dist_now = abs(closes[j] - line[j]) / line[j] * 100.0
        dist_prev = abs(closes[k] - line[k]) / line[k] * 100.0
        approach_velocity_pct = (dist_prev - dist_now) / lookback

    return {
        "trend": cur,
        "expected_flip_dir": expected,
        "trigger_line": trigger,
        "live_dist_pct": live_dist_pct,
        "provisional_cross": provisional_cross,
        "approach_velocity_pct": approach_velocity_pct,
    }


def drop_unconfirmed_candle(
    candles: list[dict],
    interval_seconds: int,
    now: float | None = None,
) -> list[dict]:
    """Pine barstate.isconfirmed: drop the last candle if it is still open.

    Expects normalized candles with a "ts" key (seconds or milliseconds).
    """
    if not candles or not interval_seconds:
        return candles
    if now is None:
        import time

        now = time.time()
    try:
        ts = float(candles[-1].get("ts") or 0)
    except (TypeError, ValueError):
        return candles
    if ts > 1e12:  # milliseconds
        ts /= 1000.0
    if ts + interval_seconds > now:
        return candles[:-1]
    return candles
