"""TDD: open-set merge of HB Active + Condor memory."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from condor.webhook.ledger import TradeLedger
from condor.webhook.open_set import open_ids_from_ledger, resolve_open_executors


def test_open_ids_from_ledger_entry_without_exit(tmp_path: Path):
    ledger = TradeLedger(tmp_path)
    ledger.append_event("s1", {"event": "entry", "executor_id": "ex-a"})
    ledger.append_event("s1", {"event": "entry", "executor_id": "ex-b"})
    ledger.append_event("s1", {"event": "exit", "executor_id": "ex-a"})
    assert open_ids_from_ledger(ledger, "s1") == ["ex-b"]


def test_resolve_merges_memory_via_detail():
    async def list_hb(**_k):
        return []

    async def detail(*, executor_id: str, **_k):
        return {
            "executor_id": executor_id,
            "status": "RUNNING",
            "side": "BUY",
            "config": {"side": "BUY"},
        }

    result = asyncio.run(
        resolve_open_executors(
            list_hb=list_hb,
            memory_ids=["mem-1"],
            get_detail=detail,
        )
    )
    assert result.ok
    assert len(result.executors) == 1
    assert result.executors[0]["executor_id"] == "mem-1"


def test_resolve_fail_closed_when_detail_errors():
    async def list_hb(**_k):
        return []

    async def boom(*, executor_id: str, **_k):
        raise RuntimeError("hb detail down")

    result = asyncio.run(
        resolve_open_executors(
            list_hb=list_hb,
            memory_ids=["mem-1"],
            get_detail=boom,
        )
    )
    assert result.fail_closed
    assert result.executors == []


def test_resolve_fail_closed_without_detail_probe():
    async def list_hb(**_k):
        return []

    result = asyncio.run(
        resolve_open_executors(list_hb=list_hb, memory_ids=["mem-1"], get_detail=None)
    )
    assert result.fail_closed


def test_legacy_memory_blocks_enter_when_hb_empty(tmp_path: Path):
    """Ledger open + empty HB list + detail still Active → flip, not ENTER."""
    import json

    from condor.webhook.models import OppositeSignalPolicy, TrailingStop, WebhookStrategy
    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_mem",
        name="M",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(0.1, 0.025),
        dry_run=False,
        controller_id="tv_webhook_mem",
        max_open_positions=1,
        cooldown_sec=0,
        on_opposite_signal=OppositeSignalPolicy.CLOSE_AND_FLIP,
    )
    ledger = TradeLedger(tmp_path)
    ledger.append_event("tv_mem", {"event": "entry", "executor_id": "mem-long"})

    created: list[object] = []
    stopped: list[str] = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "new"}

    async def fake_stop(*_a, **kwargs):
        stopped.append(str(kwargs.get("executor_id") or ""))
        return {"status": "ok"}

    async def fake_open(*_a, **_k):
        # After stop, empty; before stop still empty from HB (bug) — detail fills it.
        if stopped:
            return []
        return []

    async def fake_detail(*_a, **kwargs):
        eid = kwargs.get("executor_id")
        if stopped:
            return {"executor_id": eid, "status": "terminated"}
        return {
            "executor_id": eid,
            "status": "RUNNING",
            "side": "BUY",
            "config": {"side": "BUY"},
        }

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=fake_stop,
        list_open_executors=fake_open,
        get_executor_detail=fake_detail,
        flip_timeout_sec=0.5,
        flip_poll_sec=0.05,
    )

    async def fake_positions(*, strategy=None, **_k):
        return []

    svc.fetch_positions = fake_positions
    result = asyncio.run(
        svc.handle_alert(
            strategy,
            {"action": "sell", "symbol": "BTCUSD", "alert_id": "m1", "price": 50000},
        )
    )
    assert result["status"] == "entered"
    assert stopped[0] == "mem-long"
    events = [
        json.loads(line)
        for line in (tmp_path / "tv_mem" / "trades.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert any(e.get("event") == "flip_close" for e in events)
