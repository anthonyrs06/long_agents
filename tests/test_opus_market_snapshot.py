"""Tests for the Opus brain's leaner market_snapshot candle output.

The verbose 20-row 1m table is replaced by a compact micro-structure summary
plus a short raw tail, rendered for 1m, 5m AND 15m intervals.
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

ROUTINE_PATH = (
    Path(__file__).resolve().parents[1]
    / "trading_agents"
    / "opus_btc_perp_brain"
    / "routines"
    / "market_snapshot.py"
)


def _load_routine():
    spec = importlib.util.spec_from_file_location("opus_market_snapshot", ROUTINE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _candles(n, base=100.0):
    out = []
    for i in range(n):
        p = base + i
        out.append({
            "timestamp": 1700000000 + i * 60,
            "open": p, "high": p + 1, "low": p - 1, "close": p + 0.5, "volume": 1.0 + i * 0.1,
        })
    return out


class _FakeMarketData:
    def __init__(self, by_interval):
        self._c = by_interval

    async def get_candles(self, connector_name, trading_pair, interval, max_records):
        return self._c.get(interval, [])

    async def get_order_book(self, connector_name, trading_pair, depth):
        return {}

    async def get_funding_info(self, connector_name, trading_pair):
        return {}


class _FakeClient:
    def __init__(self, by_interval):
        self.market_data = _FakeMarketData(by_interval)


class _Ctx:
    _chat_id = 1


def _run(mod, by_interval):
    async def fake_get_client(chat_id, context=None):
        return _FakeClient(by_interval)

    mod.get_client = fake_get_client
    return asyncio.run(mod.run(mod.Config(), _Ctx()))


def test_compact_summary_and_short_tail_for_all_intervals():
    mod = _load_routine()
    text = _run(mod, {"1m": _candles(60), "5m": _candles(48), "15m": _candles(64)})

    # Compact summary line per interval
    assert "recent 10×1m:" in text
    assert "recent 10×5m:" in text
    assert "recent 10×15m:" in text

    # Short raw tail (default raw_bars=4), not a 20-row dump
    assert "### Last 4 × 1m candles" in text
    assert "### Last 4 × 5m candles" in text
    assert "### Last 4 × 15m candles" in text

    # Indicator block now covers 15m too
    assert "15m indicators" in text


def test_raw_table_is_small():
    mod = _load_routine()
    text = _run(mod, {"1m": _candles(60), "5m": _candles(48), "15m": _candles(64)})
    # No verbose 20-row table any more.
    assert "Last 20 × 1m candles" not in text
    # Each interval's raw tail has exactly raw_bars rows.
    lines = text.splitlines()
    start = lines.index("### Last 4 × 1m candles (ts | o h l c | v)")
    rows = [ln for ln in lines[start + 1 : start + 5] if "|" in ln and "v=" in ln]
    assert len(rows) == 4
