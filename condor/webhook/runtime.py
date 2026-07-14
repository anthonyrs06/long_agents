"""Wire WebhookEntryService to Hummingbot API clients."""

from __future__ import annotations

import logging
from typing import Any

from condor.fetchers.executors import create_executor, fetch_all_executors, stop_executor
from condor.webhook.context import capture_trade_context
from condor.webhook.ledger import default_trades_root
from condor.webhook.models import WebhookStrategy
from condor.webhook.service import WebhookEntryService

log = logging.getLogger(__name__)


async def _get_client(server_name: str):
    from config_manager import get_config_manager

    cm = get_config_manager()
    return await cm.get_client(server_name)


async def create_executor_for_strategy(
    *, strategy: WebhookStrategy, config: dict[str, Any], account_name: str
) -> dict[str, Any]:
    client = await _get_client(strategy.server)
    # Prefer API that accepts controller_id as kwarg; fall back to embedding in config
    try:
        return await client.executors.create_executor(
            executor_config=config,
            account_name=account_name,
            controller_id=strategy.controller_id,
        )
    except TypeError:
        return await create_executor(client, config, account_name=account_name)


async def stop_executor_for_strategy(
    *, strategy: WebhookStrategy, executor_id: str, keep_position: bool = False
) -> dict[str, Any]:
    client = await _get_client(strategy.server)
    return await stop_executor(client, executor_id, keep_position=keep_position)


async def list_open_for_strategy(*, strategy: WebhookStrategy) -> list[dict[str, Any]]:
    client = await _get_client(strategy.server)
    try:
        items = await fetch_all_executors(client, controller_ids=[strategy.controller_id])
    except TypeError:
        items = await fetch_all_executors(client)
        items = [
            ex
            for ex in items
            if str((ex.get("config") or ex).get("controller_id") or ex.get("controller_id") or "")
            == strategy.controller_id
        ]
    active = []
    for ex in items:
        status = str(ex.get("status") or ex.get("executor_status") or "").lower()
        if status in {"terminated", "completed", "failed", "stopped", "closed"}:
            continue
        active.append(ex)
    return active


async def get_mid_for_strategy(*, strategy: WebhookStrategy) -> float:
    client = await _get_client(strategy.server)
    # Try common market price endpoints
    for method_name in ("get_price", "get_prices", "get_ticker"):
        market = getattr(getattr(client, "market", None), method_name, None)
        if market is None:
            continue
        try:
            result = await market(
                connector_name=strategy.connector_name,
                trading_pair=strategy.trading_pair,
            )
            if isinstance(result, (int, float)):
                return float(result)
            if isinstance(result, dict):
                for key in ("mid_price", "price", "last", "close"):
                    if result.get(key) is not None:
                        return float(result[key])
        except Exception:
            continue

    # Fallback: last candle close
    try:
        candles = await client.market.get_candles(
            connector=strategy.connector_name,
            trading_pair=strategy.trading_pair,
            interval="1m",
            max_records=2,
        )
        if isinstance(candles, list) and candles:
            last = candles[-1]
            return float(last.get("close") or last.get("c") or 0)
        if isinstance(candles, dict):
            rows = candles.get("candles") or candles.get("data") or []
            if rows:
                last = rows[-1]
                return float(last.get("close") or last.get("c") or 0)
    except Exception:
        log.exception("candle mid fallback failed")
    return 0.0


async def fetch_candles_for_context(
    *, connector: str, trading_pair: str, interval: str, max_records: int = 650
) -> list[dict[str, Any]]:
    # Requires strategy server — set via closure in build_service
    raise RuntimeError("fetch_candles_for_context must be bound to a server")


def build_entry_service(server_name: str | None = None) -> WebhookEntryService:
    """Build a service; candle fetches use each strategy's server."""

    async def fetch_candles(*, connector: str, trading_pair: str, interval: str, max_records: int = 650, strategy: WebhookStrategy | None = None, **_):
        # strategy injected via capture wrapper
        return []

    async def capture(strategy: WebhookStrategy, *, mid: float):
        client = await _get_client(strategy.server)

        async def _candles(*, connector: str, trading_pair: str, interval: str, max_records: int = 650):
            try:
                result = await client.market.get_candles(
                    connector=connector,
                    trading_pair=trading_pair,
                    interval=interval,
                    max_records=max_records,
                )
            except Exception:
                try:
                    result = await client.market.get_candles(
                        connector_name=connector,
                        trading_pair=trading_pair,
                        interval=interval,
                        max_records=max_records,
                    )
                except Exception:
                    return []
            if isinstance(result, list):
                return result
            if isinstance(result, dict):
                return result.get("candles") or result.get("data") or []
            return []

        async def _book(*, connector: str, trading_pair: str):
            try:
                return await client.market.get_order_book(
                    connector=connector, trading_pair=trading_pair
                )
            except Exception:
                return {}

        async def _funding(*, connector: str, trading_pair: str):
            try:
                return await client.market.get_funding_info(
                    connector=connector, trading_pair=trading_pair
                )
            except Exception:
                return {}

        return await capture_trade_context(
            strategy,
            mid=mid,
            fetch_candles=_candles,
            fetch_order_book=_book,
            fetch_funding=_funding,
        )

    return WebhookEntryService(
        trades_root=default_trades_root(),
        create_executor=create_executor_for_strategy,
        stop_executor=stop_executor_for_strategy,
        get_mid_price=get_mid_for_strategy,
        list_open_executors=list_open_for_strategy,
        capture_context=capture,
    )
