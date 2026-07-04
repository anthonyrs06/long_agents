"""Candle-feed fetch alignment across agent routines.

hummingbot-api sizes a candle feed by the FIRST request's max_records for a
given (connector, pair, interval); core routines run concurrently, so any
routine requesting a small window can permanently cap the shared feed below
Target Trend's ~400-bar warm-up (the 15M_FEED_DARK incident: market_snapshot's
64-bar 15m request beat target_trend's 650 and froze TT dark for 98 ticks).

Contract: every consumer of a shared interval requests _FETCH_RECORDS (650)
and slices locally for display, keeping downstream numbers byte-identical.
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FETCH_RECORDS = 650


def _snapshot_paths() -> list[Path]:
    return sorted(REPO.glob("trading_agents/*/routines/market_snapshot.py"))


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_all_market_snapshots_fetch_650():
    """Every market_snapshot routine must request _FETCH_RECORDS for candles."""
    paths = _snapshot_paths()
    assert len(paths) >= 5, f"expected >=5 market_snapshot routines, found {paths}"
    for path in paths:
        src = path.read_text()
        assert "_FETCH_RECORDS = 650" in src, f"{path}: missing _FETCH_RECORDS = 650"
        # No hardcoded small fetch sizes left
        bad = re.findall(r'_fetch_candles\(client,\s*config,\s*"[^"]+",\s*(\d+)\)', src)
        assert not bad, f"{path}: hardcoded fetch sizes {bad} — use _FETCH_RECORDS"


def test_scalper_signals_requests_650():
    path = REPO / "trading_agents/ai_scalper_hyperliquid_btc_perps/routines/scalper_signals.py"
    if not path.exists():
        return
    src = path.read_text()
    assert "_FETCH_RECORDS" in src and "650" in src, (
        f"{path}: must request _FETCH_RECORDS (650) to avoid capping shared feeds"
    )


# ── Slicing equivalence: 650-bar feed must produce byte-identical output ──


def _candles(n, interval_sec, base=60000.0):
    out = []
    for i in range(n):
        p = base + (i % 40) * 3.0
        out.append({
            "timestamp": 1700000000 + i * interval_sec,
            "open": p, "high": p + 5, "low": p - 5, "close": p + 2, "volume": 1.0 + (i % 7),
        })
    return out


class _FakeMarketData:
    def __init__(self, by_interval):
        self._c = by_interval

    async def get_candles(self, connector_name, trading_pair, interval, max_records):
        return self._c.get(interval, [])[-max_records:]

    async def get_order_book(self, connector_name, trading_pair, depth):
        return {}

    async def get_funding_info(self, connector_name, trading_pair):
        return {}


class _FakeClient:
    def __init__(self, by_interval):
        self.market_data = _FakeMarketData(by_interval)


class _Ctx:
    _chat_id = 1


def _run_snapshot(mod, by_interval) -> str:
    async def fake_get_client(chat_id, context=None):
        return _FakeClient(by_interval)

    mod.get_client = fake_get_client
    return asyncio.run(mod.run(mod.Config(), _Ctx()))


def test_650_fetch_output_matches_legacy_windows():
    """Slicing keeps snapshot output identical to the legacy 60/48/64 windows."""
    path = REPO / "trading_agents/fable_ha_cursor_brain/routines/market_snapshot.py"
    legacy = {"1m": 60, "5m": 48, "15m": 64}
    full = {
        "1m": _candles(650, 60),
        "5m": _candles(650, 300),
        "15m": _candles(650, 900),
    }
    trimmed = {k: v[-legacy[k]:] for k, v in full.items()}

    mod_a = _load(path, "ha_snapshot_full")
    mod_b = _load(path, "ha_snapshot_trimmed")
    out_full = _run_snapshot(mod_a, full)
    out_trimmed = _run_snapshot(mod_b, trimmed)
    assert out_full == out_trimmed
