"""Wire WebhookEntryService to Hummingbot API clients."""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

from condor.fetchers.executors import create_executor, fetch_all_executors, stop_executor
from condor.webhook.context import capture_trade_context
from condor.webhook.ledger import TradeLedger, default_trades_root
from condor.webhook.models import WebhookStrategy
from condor.webhook.service import WebhookEntryService

log = logging.getLogger(__name__)

_TERMINATED = frozenset({"terminated", "completed", "failed", "stopped", "closed"})


async def _get_client(server_name: str):
    from config_manager import get_config_manager

    cm = get_config_manager()
    return await cm.get_client(server_name)


def _executor_id(ex: dict[str, Any]) -> str:
    return str(ex.get("executor_id") or ex.get("id") or "")


def _controller_id(ex: dict[str, Any]) -> str:
    return str(
        (ex.get("config") or {}).get("controller_id")
        or ex.get("controller_id")
        or ""
    )


def _is_open_executor(ex: dict[str, Any]) -> bool:
    status = str(ex.get("status") or ex.get("executor_status") or "").lower()
    return status not in _TERMINATED


async def enrich_strategies_runtime(
    strategies: list[WebhookStrategy],
    *,
    ledger: TradeLedger | None = None,
) -> dict[str, dict[str, Any]]:
    """Batch open-executor + last-event lookup for webhook strategy list/get.

    One Hummingbot fetch per distinct ``strategy.server``. Failures are isolated
    so the UI still gets strategies with count 0 + ``open_lookup_error``.
    """
    ledger = ledger or TradeLedger()
    out: dict[str, dict[str, Any]] = {}
    for s in strategies:
        last_events = ledger.read_events(s.strategy_id, limit=1)
        last_ts = None
        if last_events:
            ts = last_events[0].get("ts")
            last_ts = str(ts) if ts else None
        out[s.strategy_id] = {
            "open_executor_count": 0,
            "open_executor_ids": [],
            "last_event_ts": last_ts,
            "open_lookup_error": None,
        }

    if not strategies:
        return out

    by_server: dict[str, list[WebhookStrategy]] = defaultdict(list)
    for s in strategies:
        by_server[s.server].append(s)

    for server_name, server_strategies in by_server.items():
        wanted = {s.controller_id: s.strategy_id for s in server_strategies}
        try:
            client = await _get_client(server_name)
            controller_ids = list(wanted.keys())
            try:
                items = await fetch_all_executors(client, controller_ids=controller_ids)
            except TypeError:
                items = await fetch_all_executors(client)
        except Exception as e:
            err = str(e)[:200]
            log.warning("webhook open-executor lookup failed for server=%s: %s", server_name, err)
            for s in server_strategies:
                out[s.strategy_id]["open_lookup_error"] = err
            continue

        open_by_controller: dict[str, list[str]] = defaultdict(list)
        for ex in items:
            if not _is_open_executor(ex):
                continue
            cid = _controller_id(ex)
            if cid not in wanted:
                continue
            eid = _executor_id(ex)
            if eid:
                open_by_controller[cid].append(eid)

        for s in server_strategies:
            ids = open_by_controller.get(s.controller_id, [])
            out[s.strategy_id]["open_executor_count"] = len(ids)
            out[s.strategy_id]["open_executor_ids"] = ids

    return out


def apply_runtime_enrichment(public: dict[str, Any], runtime: dict[str, Any] | None) -> dict[str, Any]:
    """Merge runtime fields onto a strategy public dict."""
    runtime = runtime or {}
    public["open_executor_count"] = int(runtime.get("open_executor_count") or 0)
    public["open_executor_ids"] = list(runtime.get("open_executor_ids") or [])
    public["last_event_ts"] = runtime.get("last_event_ts")
    err = runtime.get("open_lookup_error")
    if err:
        public["open_lookup_error"] = err
    else:
        public["open_lookup_error"] = None
    return public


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
    return [ex for ex in items if _is_open_executor(ex)]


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
