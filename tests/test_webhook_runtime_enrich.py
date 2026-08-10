"""TDD: batch-by-server runtime enrichment for webhook strategy list/get."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from condor.webhook.ledger import TradeLedger
from condor.webhook.models import TrailingStop, WebhookStrategy
from condor.webhook.runtime import enrich_strategies_runtime


def _strategy(
    sid: str,
    *,
    server: str = "local",
    controller_id: str | None = None,
) -> WebhookStrategy:
    return WebhookStrategy(
        strategy_id=sid,
        name=sid,
        server=server,
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=30,
        margin_quote=1.0,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(0.015, 0.005),
        controller_id=controller_id or f"tv_webhook_{sid}",
    )


def test_enrich_batches_by_server_and_counts_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []

    async def fake_get_client(server_name: str):
        return {"server": server_name}

    async def fake_fetch_all(client, **filters):
        calls.append(client["server"])
        if client["server"] == "local":
            return [
                {
                    "executor_id": "open-1",
                    "status": "RUNNING",
                    "controller_id": "tv_webhook_a",
                },
                {
                    "executor_id": "dead-1",
                    "status": "TERMINATED",
                    "controller_id": "tv_webhook_a",
                },
                {
                    "executor_id": "open-b",
                    "status": "active",
                    "controller_id": "tv_webhook_b",
                },
            ]
        return []

    monkeypatch.setattr("condor.webhook.runtime._get_client", fake_get_client)
    monkeypatch.setattr("condor.webhook.runtime.fetch_all_executors", fake_fetch_all)

    strategies = [_strategy("a"), _strategy("b"), _strategy("c", server="remote")]
    ledger = TradeLedger(tmp_path)
    ledger.append_event("a", {"event": "entry", "ts": "2026-07-15T12:00:00Z"})

    result = asyncio.run(enrich_strategies_runtime(strategies, ledger=ledger))

    assert calls.count("local") == 1
    assert calls.count("remote") == 1
    assert result["a"]["open_executor_count"] == 1
    assert result["a"]["open_executor_ids"] == ["open-1"]
    assert result["a"]["last_event_ts"] == "2026-07-15T12:00:00Z"
    assert result["a"].get("open_lookup_error") in (None, "")
    assert result["b"]["open_executor_count"] == 1
    assert result["b"]["open_executor_ids"] == ["open-b"]
    assert result["c"]["open_executor_count"] == 0
    assert result["c"]["last_event_ts"] is None


def test_enrich_isolates_hummingbot_failures(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    async def fake_get_client(server_name: str):
        return {"server": server_name}

    async def fake_fetch_all(client, **filters):
        raise RuntimeError("hb down")

    monkeypatch.setattr("condor.webhook.runtime._get_client", fake_get_client)
    monkeypatch.setattr("condor.webhook.runtime.fetch_all_executors", fake_fetch_all)

    strategies = [_strategy("a")]
    result = asyncio.run(enrich_strategies_runtime(strategies, ledger=TradeLedger(tmp_path)))
    assert result["a"]["open_executor_count"] == 0
    assert result["a"]["open_executor_ids"] == []
    assert "hb down" in (result["a"].get("open_lookup_error") or "")
