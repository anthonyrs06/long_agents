"""Tests for GET /servers/{name}/market/target-trend."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import condor.web.routes.market as market_routes
from condor.web.auth import get_current_user
from condor.web.models import WebUser


def _candles(*segments: tuple[int, float], interval_sec: int = 900) -> list[dict]:
    total = sum(n for n, _ in segments)
    start = time.time() - (total + 10) * interval_sec
    out, i = [], 0
    for count, price in segments:
        for _ in range(count):
            out.append({
                "timestamp": start + i * interval_sec,
                "open": price, "high": price, "low": price,
                "close": price, "volume": 1.0,
            })
            i += 1
    return out


def _make_client(candles, monkeypatch):
    app = FastAPI()
    app.include_router(market_routes.router)
    app.dependency_overrides[get_current_user] = lambda: WebUser(id=1, username="t", role="admin")

    class _MD:
        async def get_candles(self, connector, pair, interval, max_records):
            return candles

    fake_cm = SimpleNamespace(
        has_server_access=lambda uid, name: True,
        get_client=lambda name: _async(_FakeClient()),
    )

    class _FakeClient:
        market_data = _MD()

    async def _async(v):
        return v

    monkeypatch.setattr(market_routes, "get_config_manager", lambda: fake_cm)
    market_routes._tt_cache.clear()
    return TestClient(app)


def test_returns_empty_on_insufficient_history(monkeypatch):
    tc = _make_client(_candles((50, 100.0)), monkeypatch)
    resp = tc.get("/servers/local/market/target-trend",
                  params={"connector": "hyperliquid_perpetual", "trading_pair": "BTC-USD", "interval": "15m"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["points"] == []
    assert body["signals"] == []


def test_returns_channel_points_after_warmup(monkeypatch):
    tc = _make_client(_candles((420, 100.0), (30, 110.0)), monkeypatch)
    resp = tc.get("/servers/local/market/target-trend",
                  params={"connector": "hyperliquid_perpetual", "trading_pair": "BTC-USD", "interval": "15m"})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["points"]) > 0
    p = body["points"][-1]
    assert p["sma_low"] < p["sma_high"]
    assert p["trend"] in (-1, 0, 1)
    assert p["trend"] == 1  # bullish after the up-cross
    # Each point carries a real candle timestamp.
    assert p["time"] > 0


def test_emits_sell_signal_marker(monkeypatch):
    tc = _make_client(_candles((420, 100.0), (29, 110.0), (1, 80.0)), monkeypatch)
    resp = tc.get("/servers/local/market/target-trend",
                  params={"connector": "hyperliquid_perpetual", "trading_pair": "BTC-USD", "interval": "15m"})
    assert resp.status_code == 200
    sigs = resp.json()["signals"]
    assert len(sigs) == 1
    assert sigs[0]["type"] == "sell"
    assert sigs[0]["price"] > 80.0
