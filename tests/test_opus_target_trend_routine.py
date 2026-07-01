"""Tests for the Opus brain's target_trend routine lead-up-to-flip block.

The routine keeps the confirmed 15m/1h state (source of truth) and adds a
clearly-labeled PROVISIONAL lead-up read on the forming 15m bar so the brain
can pre-position as a flip builds.
"""

from __future__ import annotations

import asyncio
import importlib.util
import time
from pathlib import Path

ROUTINE_PATH = (
    Path(__file__).resolve().parents[1]
    / "trading_agents"
    / "opus_btc_perp_brain"
    / "routines"
    / "target_trend.py"
)


def _load_routine():
    spec = importlib.util.spec_from_file_location("opus_tt_routine", ROUTINE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


def _confirmed(*segments, interval_sec):
    """Closed candles ending two bars in the past (all confirmed)."""
    total = sum(n for n, _ in segments)
    start = time.time() - (total + 2) * interval_sec
    out, i = [], 0
    for count, price in segments:
        for _ in range(count):
            out.append({
                "timestamp": start + i * interval_sec,
                "open": price, "high": price, "low": price, "close": price, "volume": 1.0,
            })
            i += 1
    return out


def _with_live_bar(confirmed, interval_sec, price):
    """Append an in-progress (unconfirmed) bar ~40% into the interval."""
    live = {
        "timestamp": time.time() - interval_sec * 0.4,
        "open": price, "high": price, "low": price, "close": price, "volume": 1.0,
    }
    return confirmed + [live]


def _run(mod, by_interval):
    async def fake_get_client(chat_id, context=None):
        return _FakeClient(by_interval)

    mod.get_client = fake_get_client
    return asyncio.run(mod.run(mod.Config(), _Ctx()))


def test_lead_up_block_present_with_forming_bar():
    mod = _load_routine()
    c15 = _confirmed((420, 100.0), (30, 110.0), interval_sec=900)
    raw15 = _with_live_bar(c15, 900, 109.0)
    c1h = _confirmed((420, 100.0), (30, 110.0), interval_sec=3600)
    text = _run(mod, {"15m": raw15, "1h": c1h})

    assert "15m: BULLISH" in text  # confirmed state retained
    assert "15m LEAD-UP (provisional" in text
    assert "% elapsed" in text
    assert "would flip" in text
    assert "PROVISIONAL" in text  # interpretation footer


def test_lead_up_handles_no_live_bar():
    mod = _load_routine()
    c15 = _confirmed((420, 100.0), (30, 110.0), interval_sec=900)
    c1h = _confirmed((420, 100.0), (30, 110.0), interval_sec=3600)
    text = _run(mod, {"15m": c15, "1h": c1h})

    assert "15m LEAD-UP" in text
    assert "no live bar" in text


def test_no_lead_up_on_insufficient_history():
    mod = _load_routine()
    text = _run(mod, {"15m": _confirmed((50, 100.0), interval_sec=900), "1h": []})
    assert "LEAD-UP (provisional" not in text
    assert "n/a" in text
