"""TDD: orphan stop planning vs Hyperliquid net."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from condor.webhook.adapter import NormalizedExecutor, StopResult
from condor.webhook.config import WebhookSettings
from condor.webhook.orphan_policy import net_amount_for_pair, plan_orphan_stops
from condor.webhook.reconciler import ExecutorReconciler
from condor.webhook.repository import WebhookRepository


def test_plan_stops_all_same_side_when_hl_flat():
    plan = plan_orphan_stops(
        [
            {"executor_id": "a", "side": 1, "created_at": 1},
            {"executor_id": "b", "side": 1, "created_at": 2},
        ],
        hl_net_amount=0.0,
        max_open_positions=1,
    )
    assert [p.reason for p in plan] == ["hl_flat", "hl_flat"]
    assert {p.executor_id for p in plan} == {"a", "b"}


def test_plan_stuck_hedge_keeps_newest():
    plan = plan_orphan_stops(
        [
            {"executor_id": "old-long", "side": 1, "created_at": 1},
            {"executor_id": "new-short", "side": 2, "created_at": 2},
        ],
        hl_net_amount=0.0,
        max_open_positions=1,
    )
    assert [p.executor_id for p in plan] == ["old-long"]
    assert plan[0].reason == "stuck_hedge"


def test_plan_stale_stuck_hedge_stops_all():
    now = 1_786_735_743.0
    plan = plan_orphan_stops(
        [
            {"executor_id": "old-long", "side": 1, "created_at": now - 600},
            {"executor_id": "new-short", "side": 2, "created_at": now - 300},
        ],
        hl_net_amount=0.0,
        max_open_positions=1,
        now=now,
        stuck_hedge_grace_sec=120.0,
    )
    assert {p.executor_id for p in plan} == {"old-long", "new-short"}
    assert {p.reason for p in plan} == {"hl_flat"}


def test_plan_stops_opposite_then_excess_same_side():
    plan = plan_orphan_stops(
        [
            {"executor_id": "old-long", "side": "BUY", "created_at": 1},
            {"executor_id": "new-long", "side": 1, "created_at": 2},
            {"executor_id": "short", "side": "SELL", "created_at": 3},
        ],
        hl_net_amount=0.0003,  # long net
        max_open_positions=1,
    )
    reasons = {p.executor_id: p.reason for p in plan}
    assert reasons["short"] == "opposite_excess"
    assert reasons["old-long"] == "max_open_excess"
    assert "new-long" not in reasons


def test_net_amount_flat_when_no_rows():
    assert net_amount_for_pair([], connector_name="hyperliquid_perpetual", trading_pair="BTC-USD") == 0.0


def test_net_amount_signed_short():
    net = net_amount_for_pair(
        [
            {
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "amount": 0.01,
                "side": "SHORT",
            }
        ],
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
    )
    assert net == pytest.approx(-0.01)


@pytest.fixture
def repo(tmp_path: Path) -> WebhookRepository:
    r = WebhookRepository(tmp_path / "webhooks.db")
    r.open()
    yield r
    r.close()


def test_reconciler_stops_orphans_when_hl_flat(repo: WebhookRepository, tmp_path: Path):
    from condor.webhook.ledger import TradeLedger

    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(
        return_value=[
            NormalizedExecutor(
                executor_id="z1",
                controller_id="ctrl-a",
                status="running",
                trading_pair="BTC-USD",
                side=1,
                amount=0.01,
                created_at=1.0,
            ),
            NormalizedExecutor(
                executor_id="z2",
                controller_id="ctrl-a",
                status="running",
                trading_pair="BTC-USD",
                side=2,
                amount=0.01,
                created_at=2.0,
            ),
        ]
    )
    adapter.stop_executor = AsyncMock(return_value=StopResult(status="ok"))

    async def fetch_positions(_server: str):
        return []  # flat

    ledger = TradeLedger(tmp_path / "trades")
    settings = WebhookSettings(execution_mode="live", full_reconcile_sec=0.01, reconcile_poll_sec=0.01)
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=settings,
        list_strategies=lambda: [
            {
                "strategy_id": "s1",
                "server": "local",
                "controller_id": "ctrl-a",
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "max_open_positions": 1,
                "enabled": True,
            }
        ],
        fetch_positions=fetch_positions,
        ledger=ledger,
        orphan_stop_enabled=True,
    )
    asyncio.run(reconciler.startup_reconcile())
    # Mixed + HL flat: keep newest (z2), stop older (z1) as stuck hedge
    assert adapter.stop_executor.await_count == 1
    adapter.stop_executor.assert_awaited_with("local", "z1", keep_position=True)
    events = ledger.read_events("s1", limit=10)
    assert sum(1 for e in events if e.get("event") == "orphan_stop") == 1


def test_reconciler_skips_orphan_stop_on_position_fetch_error(repo: WebhookRepository):
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(
        return_value=[
            NormalizedExecutor(
                executor_id="z1",
                controller_id="ctrl-a",
                status="running",
                trading_pair="BTC-USD",
                side=1,
                amount=0.01,
                created_at=1.0,
            )
        ]
    )
    adapter.stop_executor = AsyncMock(return_value=StopResult(status="ok"))

    async def boom(_server: str):
        raise RuntimeError("hl down")

    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(execution_mode="live"),
        list_strategies=lambda: [
            {
                "strategy_id": "s1",
                "server": "local",
                "controller_id": "ctrl-a",
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "max_open_positions": 1,
                "enabled": True,
            }
        ],
        fetch_positions=boom,
        orphan_stop_enabled=True,
    )
    asyncio.run(reconciler.startup_reconcile())
    assert adapter.stop_executor.await_count == 0


def test_reconciler_orphans_binding_ids_missing_from_controller_list(
    repo: WebhookRepository, tmp_path: Path
):
    """Ghosts tagged controller=main still get planned when bindings + get-by-id say RUNNING."""
    from condor.webhook.ledger import TradeLedger

    repo.bind_executor(
        request_id="r-old",
        strategy_id="s1",
        executor_id="old-long",
        trade_id="t-old",
        side=1,
    )
    repo.bind_executor(
        request_id="r-new",
        strategy_id="s1",
        executor_id="new-short",
        trade_id="t-new",
        side=2,
    )
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(return_value=[])
    adapter.get_executor = AsyncMock(
        side_effect=lambda _server, eid: NormalizedExecutor(
            executor_id=eid,
            controller_id="main",
            status="running",
            trading_pair="BTC-USD",
            side=1 if eid == "old-long" else 2,
            amount=0.01,
            created_at=1.0 if eid == "old-long" else 2.0,
        )
    )
    adapter.stop_executor = AsyncMock(return_value=StopResult(status="ok"))

    async def fetch_positions(_server: str):
        return []

    ledger = TradeLedger(tmp_path / "trades")
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(
            execution_mode="live", full_reconcile_sec=0.01, reconcile_poll_sec=0.01
        ),
        list_strategies=lambda: [
            {
                "strategy_id": "s1",
                "server": "local",
                "controller_id": "tv_webhook_s1",
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "max_open_positions": 1,
                "enabled": True,
            }
        ],
        fetch_positions=fetch_positions,
        ledger=ledger,
        orphan_stop_enabled=True,
    )
    asyncio.run(reconciler.startup_reconcile())
    stopped = [c.args[1] for c in adapter.stop_executor.await_args_list]
    assert "old-long" in stopped
    assert adapter.stop_executor.await_count >= 1


def _single_long_reconciler(
    repo: WebhookRepository,
    tmp_path: Path,
    *,
    fetch_positions,
    confirm_polls: int = 3,
    confirm_sec: float = 120.0,
):
    from condor.webhook.ledger import TradeLedger

    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(
        return_value=[
            NormalizedExecutor(
                executor_id="long-1",
                controller_id="ctrl-a",
                status="running",
                trading_pair="BTC-USD",
                side=1,
                amount=0.00617,
                created_at=1_792_080_011.0,
            )
        ]
    )
    adapter.stop_executor = AsyncMock(return_value=StopResult(status="ok"))
    ledger = TradeLedger(tmp_path / "trades")
    settings = WebhookSettings(
        execution_mode="live",
        full_reconcile_sec=60.0,
        reconcile_poll_sec=4.0,
        orphan_hl_flat_confirm_polls=confirm_polls,
        orphan_hl_flat_confirm_sec=confirm_sec,
    )
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=settings,
        list_strategies=lambda: [
            {
                "strategy_id": "1h_TT_hook",
                "server": "local",
                "controller_id": "ctrl-a",
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "max_open_positions": 1,
                "enabled": True,
            }
        ],
        fetch_positions=fetch_positions,
        ledger=ledger,
        orphan_stop_enabled=True,
    )
    return reconciler, adapter, ledger


def test_reconciler_ignores_transient_single_poll_hl_flat(
    repo: WebhookRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Regression for CzEurApB/D6MXB8jh: one HTTP-200 [] blip must NOT detach a live LONG."""
    clock = {"t": 1000.0}
    monkeypatch.setattr("condor.webhook.reconciler.time.monotonic", lambda: clock["t"])

    reconciler, adapter, ledger = _single_long_reconciler(
        repo,
        tmp_path,
        fetch_positions=AsyncMock(return_value=[]),
        confirm_polls=3,
        confirm_sec=120.0,
    )
    asyncio.run(reconciler.startup_reconcile())
    assert adapter.stop_executor.await_count == 0

    # Second flat poll 60s later — still under quorum (2 < 3 and 60s < 120s)
    clock["t"] = 1060.0
    asyncio.run(reconciler.tick())
    assert adapter.stop_executor.await_count == 0
    assert ledger.read_events("1h_TT_hook", limit=10) == []


def test_reconciler_resets_hl_flat_streak_when_position_reappears_or_errors(
    repo: WebhookRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    clock = {"t": 1000.0}
    monkeypatch.setattr("condor.webhook.reconciler.time.monotonic", lambda: clock["t"])

    live_long = [
        {
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "amount": 0.00617,
            "side": "LONG",
        }
    ]
    responses: list[Any] = [[], [], live_long, [], RuntimeError("hb blip"), []]

    async def scripted_positions(_server: str):
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    reconciler, adapter, _ = _single_long_reconciler(
        repo,
        tmp_path,
        fetch_positions=scripted_positions,
        confirm_polls=3,
        confirm_sec=120.0,
    )
    asyncio.run(reconciler.startup_reconcile())  # poll 1: []
    for step in range(5):
        clock["t"] += 60.0
        asyncio.run(reconciler.tick())

    # Streak was reset by live_long and by RuntimeError — never hit 3 consecutive flat polls.
    assert adapter.stop_executor.await_count == 0


def test_reconciler_stops_hl_flat_only_after_confirm_polls_and_window(
    repo: WebhookRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    clock = {"t": 1000.0}
    monkeypatch.setattr("condor.webhook.reconciler.time.monotonic", lambda: clock["t"])

    reconciler, adapter, ledger = _single_long_reconciler(
        repo,
        tmp_path,
        fetch_positions=AsyncMock(return_value=[]),
        confirm_polls=3,
        confirm_sec=120.0,
    )
    asyncio.run(reconciler.startup_reconcile())  # t=1000, streak=1, elapsed=0
    assert adapter.stop_executor.await_count == 0

    clock["t"] = 1060.0
    asyncio.run(reconciler.tick())  # t=1060, streak=2, elapsed=60
    assert adapter.stop_executor.await_count == 0

    clock["t"] = 1120.0
    asyncio.run(reconciler.tick())  # t=1120, streak=3, elapsed=120 -> confirmed!
    assert adapter.stop_executor.await_count == 1
    adapter.stop_executor.assert_awaited_with("local", "long-1", keep_position=True)
    events = ledger.read_events("1h_TT_hook", limit=10)
    assert len(events) == 1
    assert events[0]["reason"] == "hl_flat"


def test_reconciler_stops_opposite_excess_immediately_without_flat_quorum(
    repo: WebhookRepository, tmp_path: Path
):
    """When HL confirms a real SHORT position, an opposite LONG executor still stops immediately."""
    short_pos = [
        {
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "amount": 0.00617,
            "side": "SHORT",
        }
    ]
    reconciler, adapter, _ = _single_long_reconciler(
        repo,
        tmp_path,
        fetch_positions=AsyncMock(return_value=short_pos),
        confirm_polls=3,
        confirm_sec=120.0,
    )
    asyncio.run(reconciler.startup_reconcile())
    assert adapter.stop_executor.await_count == 1
    adapter.stop_executor.assert_awaited_with("local", "long-1", keep_position=False)
