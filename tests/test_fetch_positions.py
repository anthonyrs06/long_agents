"""TDD: fetch_positions must fail closed — never treat API errors as flat."""

from __future__ import annotations

import asyncio

import pytest


class _BoomTrading:
    async def get_positions(self, limit: int = 100):
        raise RuntimeError("hl down")


class _OkTrading:
    def __init__(self, payload):
        self.payload = payload

    async def get_positions(self, limit: int = 100):
        return self.payload


class _Client:
    def __init__(self, trading):
        self.trading = trading


def test_fetch_positions_raises_on_api_error():
    from condor.fetchers.positions import fetch_positions

    with pytest.raises(RuntimeError, match="hl down"):
        asyncio.run(fetch_positions(_Client(_BoomTrading())))


def test_fetch_positions_returns_rows_on_success():
    from condor.fetchers.positions import fetch_positions

    rows = [{"connector_name": "hyperliquid_perpetual", "trading_pair": "BTC-USD", "amount": 0.01}]
    out = asyncio.run(fetch_positions(_Client(_OkTrading({"data": rows}))))
    assert out == rows


def test_fetch_positions_empty_list_means_truly_flat_not_error():
    from condor.fetchers.positions import fetch_positions

    out = asyncio.run(fetch_positions(_Client(_OkTrading({"data": []}))))
    assert out == []
