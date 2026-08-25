"""TDD: ExecutorReconciler startup and periodic reconciliation."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from condor.webhook.adapter import NormalizedExecutor
from condor.webhook.config import WebhookSettings
from condor.webhook.reconciler import ExecutorReconciler
from condor.webhook.repository import WebhookRepository


@pytest.fixture
def repo(tmp_path: Path) -> WebhookRepository:
    r = WebhookRepository(tmp_path / "webhooks.db")
    r.open()
    yield r
    r.close()


def _nex(
    eid: str,
    *,
    controller_id: str = "ctrl-a",
    status: str = "running",
    side: int | None = 1,
    pnl: float | None = None,
    close_type: str | None = None,
) -> NormalizedExecutor:
    return NormalizedExecutor(
        executor_id=eid,
        controller_id=controller_id,
        status=status,
        trading_pair="BTC-USD",
        side=side,
        amount=0.01,
        created_at=1000.0,
        close_type=close_type,
        pnl=pnl,
        raw={"executor_id": eid, "status": status},
    )


def _strategies() -> list[dict[str, Any]]:
    return [
        {
            "strategy_id": "s1",
            "server": "local",
            "controller_id": "ctrl-a",
        },
        {
            "strategy_id": "s2",
            "server": "local",
            "controller_id": "ctrl-b",
        },
        {
            "strategy_id": "s3",
            "server": "remote",
            "controller_id": "ctrl-c",
        },
    ]


def test_startup_reconcile_rebuilds_bindings_and_gates_consumption(repo: WebhookRepository):
    adapter = AsyncMock()

    async def list_executors(server: str, controller_id: str):
        if server == "local" and controller_id == "ctrl-a":
            return [
                _nex("ex-open"),
                _nex("ex-dead", status="terminated", pnl=1.5, close_type="take_profit"),
            ]
        if server == "local" and controller_id == "ctrl-b":
            return []
        if server == "remote" and controller_id == "ctrl-c":
            return [_nex("ex-remote", controller_id="ctrl-c")]
        return []

    adapter.list_executors = AsyncMock(side_effect=list_executors)

    repo.bind_executor(
        request_id="r-dead",
        strategy_id="s1",
        executor_id="ex-dead",
        trade_id="t-dead",
        side=1,
    )

    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(),
        list_strategies=_strategies,
    )
    assert reconciler.consumption_allowed is False

    asyncio.run(reconciler.startup_reconcile())

    assert reconciler.consumption_allowed is True
    assert repo.get_runtime("reconcile_complete") == "1"
    open_bindings = repo.list_open_bindings()
    open_ids = {b["executor_id"] for b in open_bindings}
    assert "ex-open" in open_ids
    assert "ex-remote" in open_ids
    assert "ex-dead" not in open_ids
    dead = repo.get_binding_by_executor("ex-dead")
    assert dead is not None
    assert int(dead["exit_recorded"]) == 1
    assert dead["pnl"] == pytest.approx(1.5)


def test_startup_failure_keeps_consumption_disabled(repo: WebhookRepository):
    repo.set_runtime("reconcile_complete", "1")
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(side_effect=RuntimeError("hb down"))

    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(),
        list_strategies=_strategies,
    )
    with pytest.raises(RuntimeError):
        asyncio.run(reconciler.startup_reconcile())
    assert reconciler.consumption_allowed is False
    assert repo.get_runtime("reconcile_complete") != "1"


def test_tick_retries_startup_after_failure(repo: WebhookRepository):
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(side_effect=RuntimeError("hb down"))
    adapter.get_executor = AsyncMock(return_value=None)

    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(reconcile_poll_sec=0.0, full_reconcile_sec=0.0),
        list_strategies=_strategies,
    )
    with pytest.raises(RuntimeError):
        asyncio.run(reconciler.startup_reconcile())
    assert reconciler.consumption_allowed is False

    adapter.list_executors = AsyncMock(return_value=[])
    asyncio.run(reconciler.tick())
    assert reconciler.consumption_allowed is True
    assert repo.get_runtime("reconcile_complete") == "1"


def test_failed_fetch_never_marks_vanished(repo: WebhookRepository):
    repo.bind_executor(
        request_id="r1",
        strategy_id="s1",
        executor_id="ex-alive",
        trade_id="t1",
        side=1,
    )
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(side_effect=RuntimeError("timeout"))

    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(reconcile_poll_sec=0.01, full_reconcile_sec=999),
        list_strategies=_strategies,
    )
    reconciler._reconcile_complete = True  # noqa: SLF001
    repo.set_runtime("reconcile_complete", "1")

    asyncio.run(reconciler.tick())

    binding = repo.get_binding_by_executor("ex-alive")
    assert binding is not None
    assert int(binding["exit_recorded"]) == 0


def test_tick_records_exit_idempotently(repo: WebhookRepository):
    repo.bind_executor(
        request_id="r1",
        strategy_id="s1",
        executor_id="ex-1",
        trade_id="t1",
        side=1,
    )
    adapter = AsyncMock()

    async def list_executors(server: str, controller_id: str):
        if controller_id == "ctrl-a":
            return [_nex("ex-1", status="terminated", pnl=2.0, close_type="stop_loss")]
        return []

    adapter.list_executors = AsyncMock(side_effect=list_executors)
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(reconcile_poll_sec=0.0, full_reconcile_sec=999),
        list_strategies=_strategies,
    )
    reconciler._reconcile_complete = True  # noqa: SLF001

    async def run():
        await reconciler.tick()
        await reconciler.tick()

    asyncio.run(run())

    binding = repo.get_binding_by_executor("ex-1")
    assert int(binding["exit_recorded"]) == 1
    assert binding["close_type"] == "stop_loss"
    assert binding["pnl"] == pytest.approx(2.0)


def test_tick_full_reconcile_interval(repo: WebhookRepository, monkeypatch: pytest.MonkeyPatch):
    repo.bind_executor(
        request_id="r1",
        strategy_id="s1",
        executor_id="ex-1",
        trade_id="t1",
        side=1,
    )
    clock = {"t": 100.0}

    def fake_time():
        return clock["t"]

    monkeypatch.setattr("condor.webhook.reconciler.time.monotonic", fake_time)

    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(return_value=[_nex("ex-1")])
    settings = WebhookSettings(reconcile_poll_sec=4.0, full_reconcile_sec=60.0)
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=settings,
        list_strategies=_strategies,
    )
    reconciler._reconcile_complete = True  # noqa: SLF001
    reconciler._last_poll_at = 100.0  # noqa: SLF001
    reconciler._last_full_at = 100.0  # noqa: SLF001

    clock["t"] = 104.0
    asyncio.run(reconciler.tick())
    poll_calls = adapter.list_executors.await_count
    assert poll_calls >= 1

    clock["t"] = 165.0
    asyncio.run(reconciler.tick())
    assert adapter.list_executors.await_count > poll_calls


def test_poll_does_not_vanish_when_get_by_id_still_running(repo: WebhookRepository):
    repo.bind_executor(
        request_id="r1",
        strategy_id="s1",
        executor_id="ex-main",
        trade_id="t1",
        side=1,
    )
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(return_value=[])
    adapter.get_executor = AsyncMock(
        return_value=_nex("ex-main", controller_id="main", status="running")
    )
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(reconcile_poll_sec=0.0, full_reconcile_sec=999),
        list_strategies=_strategies,
    )
    reconciler._reconcile_complete = True  # noqa: SLF001
    repo.set_runtime("reconcile_complete", "1")
    asyncio.run(reconciler.tick())
    binding = repo.get_binding_by_executor("ex-main")
    assert int(binding["exit_recorded"]) == 0
    adapter.get_executor.assert_awaited()


def test_poll_does_not_vanish_when_get_by_id_errors(repo: WebhookRepository):
    repo.bind_executor(
        request_id="r1",
        strategy_id="s1",
        executor_id="ex-alive",
        trade_id="t1",
        side=1,
    )
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(return_value=[])
    adapter.get_executor = AsyncMock(side_effect=RuntimeError("hb blip"))
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(reconcile_poll_sec=0.0, full_reconcile_sec=999),
        list_strategies=_strategies,
    )
    reconciler._reconcile_complete = True  # noqa: SLF001
    repo.set_runtime("reconcile_complete", "1")
    asyncio.run(reconciler.tick())
    binding = repo.get_binding_by_executor("ex-alive")
    assert int(binding["exit_recorded"]) == 0


def test_poll_vanishes_only_when_get_by_id_confirms_gone(repo: WebhookRepository):
    repo.bind_executor(
        request_id="r1",
        strategy_id="s1",
        executor_id="ex-gone",
        trade_id="t1",
        side=1,
    )
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(return_value=[])
    adapter.get_executor = AsyncMock(return_value=None)
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(reconcile_poll_sec=0.0, full_reconcile_sec=999),
        list_strategies=_strategies,
    )
    reconciler._reconcile_complete = True  # noqa: SLF001
    repo.set_runtime("reconcile_complete", "1")
    asyncio.run(reconciler.tick())
    binding = repo.get_binding_by_executor("ex-gone")
    assert int(binding["exit_recorded"]) == 1
    assert binding["close_type"] == "vanished"


def test_consumption_allowed_reads_runtime_flag(repo: WebhookRepository):
    adapter = AsyncMock()
    adapter.list_executors = AsyncMock(return_value=[])
    reconciler = ExecutorReconciler(
        repo=repo,
        adapter=adapter,
        settings=WebhookSettings(),
        list_strategies=lambda: [],
    )
    assert reconciler.consumption_allowed is False
    repo.set_runtime("reconcile_complete", "1")
    reconciler._reconcile_complete = True  # noqa: SLF001
    assert reconciler.consumption_allowed is True
