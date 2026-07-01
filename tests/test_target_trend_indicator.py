"""Tests for the Target Trend (Big Beluga) indicator port and core routine.

The indicator is a pure-python port of hummingbot-api's
bots/controllers/directional_trading/target_trend.py (Pine v5 semantics):
SMA(length) of highs/lows shifted by sma(atr(200), 200) * 0.8 forms a band
channel; close crossing above/below flips a persistent trend state. Trend is
undefined until the first cross, and the first-ever flip emits no signal.
"""

from __future__ import annotations

import asyncio
import importlib.util
import time
from pathlib import Path

from condor.trading_agent.indicators import (
    drop_unconfirmed_candle,
    target_trend,
    target_trend_flip_proximity,
)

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


# ---------------------------------------------------------------------------
# target_trend indicator
# ---------------------------------------------------------------------------


def test_insufficient_history_returns_none():
    h, l, c = _bars((WARMUP - 1, 100.0))
    assert target_trend(h, l, c) is None


def test_flat_series_has_no_regime():
    h, l, c = _bars((450, 100.0))
    out = target_trend(h, l, c)
    assert out is not None
    assert out["trend"] == 0
    assert out["signal_up"] is False
    assert out["signal_dn"] is False
    assert out["bars_since_flip"] is None


def test_bull_cross_sets_trend_without_first_signal():
    # 420 flat then 30 bars at a higher level: the jump bar crosses above
    # sma_high -> bullish. First-ever flip emits no signal (Pine na trend[1]).
    h, l, c = _bars((420, 100.0), (30, 110.0))
    out = target_trend(h, l, c)
    assert out is not None
    assert out["trend"] == 1
    assert out["bars_since_flip"] == 29
    assert out["signal_up"] is False
    assert out["signal_dn"] is False
    # Bullish regime: the active band is the lower (trailing stop) line
    assert out["band"] is not None
    assert out["band"] < 110.0
    assert out["close_vs_band_pct"] > 0


def test_bear_flip_emits_signal_on_flip_bar():
    # Bull regime established, then a drop on the final bar -> cross down with
    # prev trend bullish -> signal_dn fires, bars_since_flip == 0.
    h, l, c = _bars((420, 100.0), (29, 110.0), (1, 80.0))
    out = target_trend(h, l, c)
    assert out is not None
    assert out["trend"] == -1
    assert out["bars_since_flip"] == 0
    assert out["signal_dn"] is True
    assert out["signal_up"] is False
    # Bearish regime: the active band is the upper line, above the close
    assert out["band"] is not None
    assert out["band"] > 80.0
    assert out["close_vs_band_pct"] < 0


def test_bull_flip_after_bear_emits_buy_signal():
    h, l, c = _bars((420, 100.0), (10, 80.0), (1, 120.0))
    out = target_trend(h, l, c)
    assert out is not None
    assert out["trend"] == 1
    assert out["signal_up"] is True
    assert out["bars_since_flip"] == 0


# ---------------------------------------------------------------------------
# target_trend_flip_proximity (lead-up to flip)
# ---------------------------------------------------------------------------


def test_proximity_none_on_insufficient_history():
    h, l, c = _bars((WARMUP - 1, 100.0))
    assert target_trend_flip_proximity(h, l, c, live_price=100.0) is None


def test_proximity_bearish_watches_buy_flip_at_sma_high():
    # Bearish regime: the trend flips bullish only if close crosses sma_high.
    h, l, c = _bars((420, 100.0), (29, 110.0), (1, 80.0))
    state = target_trend(h, l, c)
    assert state["trend"] == -1
    trigger = state["band"]  # bearish band == sma_high

    # Live price still below the trigger: approaching, no provisional cross.
    below = target_trend_flip_proximity(h, l, c, live_price=trigger * 0.99)
    assert below["expected_flip_dir"] == "buy"
    assert below["trigger_line"] == trigger
    assert below["provisional_cross"] is False
    assert below["live_dist_pct"] < 0

    # Live price pops above the trigger: provisional BUY flip forming.
    above = target_trend_flip_proximity(h, l, c, live_price=trigger * 1.01)
    assert above["provisional_cross"] is True
    assert above["live_dist_pct"] > 0


def test_proximity_bullish_watches_sell_flip_at_sma_low():
    h, l, c = _bars((420, 100.0), (30, 110.0))
    state = target_trend(h, l, c)
    assert state["trend"] == 1
    trigger = state["band"]  # bullish band == sma_low

    state_prox = target_trend_flip_proximity(h, l, c, live_price=trigger * 0.99)
    assert state_prox["expected_flip_dir"] == "sell"
    assert state_prox["trigger_line"] == trigger
    assert state_prox["provisional_cross"] is True  # live below sma_low
    assert state_prox["live_dist_pct"] < 0


def test_proximity_velocity_is_negative_when_price_pulls_away():
    # Closes ramp to 110 then drop to 80 -> moving away from sma_high (buy
    # trigger) over the last few confirmed bars -> negative approach velocity.
    h, l, c = _bars((420, 100.0), (29, 110.0), (1, 80.0))
    prox = target_trend_flip_proximity(h, l, c, live_price=80.0, lookback=3)
    assert prox["approach_velocity_pct"] is not None
    assert prox["approach_velocity_pct"] < 0


# ---------------------------------------------------------------------------
# drop_unconfirmed_candle
# ---------------------------------------------------------------------------


def _candle(ts: float, price: float = 100.0) -> dict:
    return {"ts": ts, "o": price, "h": price, "l": price, "c": price, "v": 1.0}


def test_drop_unconfirmed_removes_in_progress_bar():
    now = time.time()
    candles = [_candle(now - 1800), _candle(now - 900), _candle(now - 60)]
    out = drop_unconfirmed_candle(candles, 900, now=now)
    assert len(out) == 2


def test_drop_unconfirmed_keeps_closed_bar():
    now = time.time()
    candles = [_candle(now - 1800), _candle(now - 900)]
    out = drop_unconfirmed_candle(candles, 900, now=now)
    assert len(out) == 2


def test_drop_unconfirmed_handles_ms_timestamps():
    now = time.time()
    candles = [_candle((now - 900) * 1000), _candle((now - 60) * 1000)]
    out = drop_unconfirmed_candle(candles, 900, now=now)
    assert len(out) == 1


def test_drop_unconfirmed_empty_input():
    assert drop_unconfirmed_candle([], 900) == []


# ---------------------------------------------------------------------------
# target_trend core routine (agent-local)
# ---------------------------------------------------------------------------

ROUTINE_PATH = (
    Path(__file__).resolve().parents[1]
    / "trading_agents"
    / "fable_btc_perp_brain"
    / "routines"
    / "target_trend.py"
)


def _load_routine():
    spec = importlib.util.spec_from_file_location("tt_routine_under_test", ROUTINE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeMarketData:
    def __init__(self, candles_by_interval: dict[str, list[dict]]):
        self._candles = candles_by_interval

    async def get_candles(self, connector_name, trading_pair, interval, max_records):
        return self._candles.get(interval, [])


class _FakeClient:
    def __init__(self, candles_by_interval: dict[str, list[dict]]):
        self.market_data = _FakeMarketData(candles_by_interval)


class _Ctx:
    _chat_id = 1


def _candle_series(*segments: tuple[int, float], interval_sec: int) -> list[dict]:
    """Closed candles ending well in the past (all confirmed)."""
    total = sum(n for n, _ in segments)
    start = time.time() - (total + 10) * interval_sec
    out = []
    i = 0
    for count, price in segments:
        for _ in range(count):
            out.append({
                "timestamp": start + i * interval_sec,
                "open": price, "high": price, "low": price,
                "close": price, "volume": 1.0,
            })
            i += 1
    return out


def _run_routine(mod, candles_by_interval):
    async def fake_get_client(chat_id, context=None):
        return _FakeClient(candles_by_interval)

    mod.get_client = fake_get_client
    return asyncio.run(mod.run(mod.Config(), _Ctx()))


def test_routine_reports_both_timeframes():
    mod = _load_routine()
    text = _run_routine(mod, {
        "15m": _candle_series((420, 100.0), (30, 110.0), interval_sec=900),
        "1h": _candle_series((420, 100.0), (29, 110.0), (1, 80.0), interval_sec=3600),
    })
    assert "TARGET TREND" in text
    assert "15m: BULLISH" in text
    assert "1h: BEARISH" in text
    assert "ADVISORY" in text.upper()


def test_routine_degrades_on_insufficient_history():
    mod = _load_routine()
    text = _run_routine(mod, {
        "15m": _candle_series((50, 100.0), interval_sec=900),
        "1h": [],
    })
    assert "TARGET TREND" in text
    assert "n/a" in text
    assert "need" in text  # explains the warmup requirement


def test_routine_handles_no_client():
    mod = _load_routine()

    async def no_client(chat_id, context=None):
        return None

    mod.get_client = no_client
    text = asyncio.run(mod.run(mod.Config(), _Ctx()))
    assert "No server" in text or "n/a" in text


# ---------------------------------------------------------------------------
# regime_radar feed capacity (shared hummingbot-api candle feeds)
# ---------------------------------------------------------------------------
# hummingbot-api keys candle feeds by (connector, pair, interval) and the
# CREATING request's max_records permanently caps the feed buffer. regime_radar
# and target_trend share the 15m/1h feeds, so regime_radar must request the
# larger capacity (>= TT warmup) even though it only computes on 100 bars.

REGIME_RADAR_PATH = ROUTINE_PATH.parent / "regime_radar.py"


class _CapturingMarketData:
    def __init__(self, candles_by_interval: dict[str, list[dict]]):
        self._candles = candles_by_interval
        self.requests: list[tuple[str, int]] = []

    async def get_candles(self, connector_name, trading_pair, interval, max_records):
        self.requests.append((interval, max_records))
        return self._candles.get(interval, [])


def test_regime_radar_requests_target_trend_capacity():
    spec = importlib.util.spec_from_file_location("rr_under_test", REGIME_RADAR_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    market_data = _CapturingMarketData({
        "15m": _candle_series((650, 100.0), interval_sec=900),
        "1h": _candle_series((650, 100.0), interval_sec=3600),
    })

    class _Client:
        pass

    client = _Client()
    client.market_data = market_data

    async def fake_get_client(chat_id, context=None):
        return client

    mod.get_client = fake_get_client
    text = asyncio.run(mod.run(mod.Config(), _Ctx()))

    # Requests must create feeds big enough for target_trend's warmup
    assert all(records >= 650 for _, records in market_data.requests)
    # But regime math stays on the original 100-bar window
    assert "bars_15m: 100" in text
    assert "bars_1h: 100" in text
