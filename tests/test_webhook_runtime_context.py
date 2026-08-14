"""TDD: webhook context candles use market_data client (not client.market)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from condor.webhook.models import ContextPrefs, TrailingStop, WebhookStrategy


def _strategy() -> WebhookStrategy:
    return WebhookStrategy(
        strategy_id="ctx_candles",
        name="ctx",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(0.1, 0.025),
        context=ContextPrefs(
            heikin_ashi=False,
            target_trend=False,
            candles_raw=["1m"],
            order_book=False,
            funding=False,
        ),
    )


def test_runtime_candles_use_market_data_get_candles(monkeypatch):
    from condor.webhook import runtime

    candles = [
        {"timestamp": 1, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10},
        {"timestamp": 2, "open": 1.5, "high": 2.5, "low": 1, "close": 2, "volume": 11},
    ]
    market_data = SimpleNamespace(
        get_candles=AsyncMock(return_value={"data": candles}),
        get_prices=AsyncMock(return_value={"prices": {"BTC-USD": 50000.0}}),
    )
    client = SimpleNamespace(market_data=market_data, market=MagicMock())

    async def fake_get_client(_server: str):
        return client

    monkeypatch.setattr(runtime, "_get_client", fake_get_client)
    svc = runtime.build_entry_service()
    assert svc.capture_context is not None

    ctx = asyncio.run(svc.capture_context(_strategy(), mid=0.0))
    assert float(ctx["mid"]) == 50000.0
    raw = (ctx.get("candles_raw") or {}).get("1m") or []
    assert len(raw) >= 2
    assert market_data.get_candles.await_count >= 1
    client.market.get_candles.assert_not_called()


def test_runtime_fetch_positions_for_strategy(monkeypatch):
    from condor.webhook import runtime

    positions = [
        {
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "amount": 0,
        }
    ]

    async def fake_get_client(_server: str):
        return object()

    async def fake_fetch(client, **_k):
        return positions

    monkeypatch.setattr(runtime, "_get_client", fake_get_client)
    monkeypatch.setattr("condor.fetchers.positions.fetch_positions", fake_fetch)
    out = asyncio.run(runtime.fetch_positions_for_strategy(strategy=_strategy()))
    assert out == positions
