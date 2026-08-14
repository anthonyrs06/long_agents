"""TDD: wait-until-flat uses Hyperliquid net, fail-closed on fetch error."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from condor.webhook.flip_flat import wait_until_exchange_flat


def test_hl_flat_succeeds_even_if_hb_still_lists_active():
    """Exchange flat is the gate — HB Active lag must not block the flip."""
    fetch = AsyncMock(
        return_value=[
            {
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "amount": 0.0,
                "side": "LONG",
            }
        ]
    )
    list_open = AsyncMock(
        return_value=[{"executor_id": "zombie", "status": "RUNNING"}]
    )
    ok = asyncio.run(
        wait_until_exchange_flat(
            connector_name="hyperliquid_perpetual",
            trading_pair="BTC-USD",
            fetch_positions=fetch,
            list_open_executors=list_open,
            timeout_sec=1.0,
            poll_sec=0.05,
        )
    )
    assert ok is True
    fetch.assert_awaited()


def test_hl_net_nonzero_times_out_even_if_hb_empty():
    fetch = AsyncMock(
        return_value=[
            {
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "amount": 0.01,
                "side": "LONG",
            }
        ]
    )
    list_open = AsyncMock(return_value=[])
    ok = asyncio.run(
        wait_until_exchange_flat(
            connector_name="hyperliquid_perpetual",
            trading_pair="BTC-USD",
            fetch_positions=fetch,
            list_open_executors=list_open,
            timeout_sec=0.2,
            poll_sec=0.05,
        )
    )
    assert ok is False


def test_ambiguous_net_fail_closed():
    fetch = AsyncMock(
        return_value=[
            {
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "side": "LONG",
            }
        ]
    )
    ok = asyncio.run(
        wait_until_exchange_flat(
            connector_name="hyperliquid_perpetual",
            trading_pair="BTC-USD",
            fetch_positions=fetch,
            list_open_executors=None,
            timeout_sec=0.2,
            poll_sec=0.05,
        )
    )
    assert ok is False


def test_fetch_positions_error_fail_closed():
    fetch = AsyncMock(side_effect=RuntimeError("hl down"))
    ok = asyncio.run(
        wait_until_exchange_flat(
            connector_name="hyperliquid_perpetual",
            trading_pair="BTC-USD",
            fetch_positions=fetch,
            list_open_executors=AsyncMock(return_value=[]),
            timeout_sec=0.2,
            poll_sec=0.05,
        )
    )
    assert ok is False


def test_missing_fetch_positions_fail_closed():
    ok = asyncio.run(
        wait_until_exchange_flat(
            connector_name="hyperliquid_perpetual",
            trading_pair="BTC-USD",
            fetch_positions=None,
            list_open_executors=AsyncMock(return_value=[]),
            timeout_sec=0.2,
            poll_sec=0.05,
        )
    )
    assert ok is False


def test_no_position_rows_means_flat():
    fetch = AsyncMock(return_value=[])
    ok = asyncio.run(
        wait_until_exchange_flat(
            connector_name="hyperliquid_perpetual",
            trading_pair="BTC-USD",
            fetch_positions=fetch,
            list_open_executors=None,
            timeout_sec=1.0,
            poll_sec=0.05,
        )
    )
    assert ok is True
