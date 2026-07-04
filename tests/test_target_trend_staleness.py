"""target_trend routine surfaces feed staleness explicitly.

When the newest confirmed candle is older than 3x the interval, the routine
appends a STALE marker so the agent journals a fact instead of inferring a
frozen feed from bar counts (15M_FEED_DARK incident)."""

from __future__ import annotations

import asyncio
import importlib.util
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ROUTINE = REPO / "trading_agents/fable_ha_cursor_brain/routines/target_trend.py"


def _load():
    spec = importlib.util.spec_from_file_location("ha_target_trend_stale", ROUTINE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _candles(n, interval_sec, end_ts):
    out = []
    start = end_ts - (n - 1) * interval_sec
    for i in range(n):
        p = 60000.0 + (i % 30) * 4.0
        out.append({
            "timestamp": start + i * interval_sec,
            "open": p, "high": p + 6, "low": p - 6, "close": p + 2, "volume": 2.0,
        })
    return out


class _FakeMarketData:
    def __init__(self, by_interval):
        self._c = by_interval

    async def get_candles(self, connector_name, trading_pair, interval, max_records):
        return self._c.get(interval, [])


class _FakeClient:
    def __init__(self, by_interval):
        self.market_data = _FakeMarketData(by_interval)


class _Ctx:
    _chat_id = 1


def _run(mod, by_interval) -> str:
    async def fake_get_client(chat_id, context=None):
        return _FakeClient(by_interval)

    mod.get_client = fake_get_client
    return asyncio.run(mod.run(mod.Config(), _Ctx()))


def test_stale_feed_marked():
    mod = _load()
    now = time.time()
    # 63 bars ending ~7h ago on the 15m frame — frozen-feed scenario
    stale_end = now - 7 * 3600
    by_interval = {
        "5m": _candles(63, 300, stale_end),
        "15m": _candles(63, 900, stale_end),
        "1h": _candles(63, 3600, now - 3600),
    }
    out = _run(mod, by_interval)
    assert "STALE" in out
    assert "need ~" in out  # still reports the warm-up shortfall


def test_fresh_feed_not_marked():
    mod = _load()
    now = time.time()
    by_interval = {
        "5m": _candles(63, 300, now - 150),
        "15m": _candles(63, 900, now - 450),
        "1h": _candles(63, 3600, now - 1800),
    }
    out = _run(mod, by_interval)
    assert "STALE" not in out
