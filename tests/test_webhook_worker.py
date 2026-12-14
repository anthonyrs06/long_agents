"""TDD: supervised leased webhook worker."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from condor.webhook.adapter import CreateResult, StopResult
from condor.webhook.config import WebhookSettings
from condor.webhook.repository import WebhookRepository
from condor.webhook.worker import WebhookWorker


class FakeAdapter:
    def __init__(self) -> None:
        self.creates: list[dict[str, Any]] = []
        self.stops: list[str] = []
        self.create_result = CreateResult(status="ok", executor_id="ex1")
        self.list_result: list = []
        self.details: dict[str, Any] = {}
        self.clear_list_after_stop = True

    async def list_executors(self, server: str, controller_id: str):
        return list(self.list_result)

    async def create_executor(self, server: str, account_name: str, config: dict[str, Any]):
        self.creates.append(config)
        return self.create_result

    async def stop_executor(self, server: str, executor_id: str, keep_position: bool = False):
        self.stops.append(executor_id)
        if self.clear_list_after_stop:
            self.list_result = [
                ex for ex in self.list_result if getattr(ex, "executor_id", None) != executor_id
            ]
        return StopResult(status="ok")

    async def get_executor(self, server: str, executor_id: str):
        return self.details.get(executor_id)


class FakeReconciler:
    def __init__(self, allowed: bool = True) -> None:
        self._allowed = allowed

    @property
    def consumption_allowed(self) -> bool:
        return self._allowed


def _strategy_dict(sid: str = "s1") -> dict[str, Any]:
    return {
        "strategy_id": sid,
        "name": sid,
        "server": "local",
        "connector_name": "hyperliquid_perpetual",
        "trading_pair": "BTC-USD",
        "leverage": 10,
        "margin_quote": 1.0,
        "take_profit": 0.02,
        "stop_loss": 0.01,
        "trailing_stop": {"activation_price": 0.015, "trailing_delta": 0.005},
        "controller_id": f"tv_webhook_{sid}",
        "enabled": True,
        "dry_run": False,
        "cooldown_sec": 0,
        "account_name": "master_account",
        "on_opposite_signal": "close_and_flip",
        "max_open_positions": 1,
    }


@pytest.fixture
def repo(tmp_path: Path) -> WebhookRepository:
    r = WebhookRepository(tmp_path / "webhooks.db")
    r.open()
    yield r
    r.close()


def test_worker_does_not_claim_until_reconcile_allows(repo: WebhookRepository):
    adapter = FakeAdapter()
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30, worker_poll_ms=10)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=False),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:a1",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "a1"},
        now=time.time(),
    )
    processed = asyncio.run(worker.process_once())
    assert processed == 0
    assert adapter.creates == []


def test_worker_executes_accepted_alert(repo: WebhookRepository):
    adapter = FakeAdapter()
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30, worker_poll_ms=10)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:a2",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "symbol": "BTCUSD", "alert_id": "a2"},
        now=time.time(),
    )
    processed = asyncio.run(worker.process_once())
    assert processed == 1
    assert len(adapter.creates) == 1
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "executed"
    assert repo.get_binding_by_executor("ex1") is not None


def test_shadow_mode_does_not_create_executor(repo: WebhookRepository):
    adapter = FakeAdapter()
    settings = WebhookSettings(execution_mode="shadow", lease_ttl_sec=30)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:shadow",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "shadow"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.creates == []
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "executed"


def test_same_strategy_serialized_opposite_order(repo: WebhookRepository):
    adapter = FakeAdapter()
    order: list[str] = []

    async def _create(server, account_name, config):
        order.append(str(config.get("side")))
        await asyncio.sleep(0.01)
        return CreateResult(status="ok", executor_id=f"ex-{config.get('side')}")

    adapter.create_executor = _create  # type: ignore
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:first",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "first"},
        now=1.0,
    )
    asyncio.run(worker.process_once())
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:second",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "sell", "alert_id": "second"},
        now=2.0,
    )
    asyncio.run(worker.process_once())
    assert order == ["1", "2"]


def test_transient_failure_schedules_retry(repo: WebhookRepository):
    adapter = FakeAdapter()
    adapter.create_result = CreateResult(status="transient", error="hb down")
    settings = WebhookSettings(
        execution_mode="live", lease_ttl_sec=30, max_retries=4, retry_base_sec=1.0
    )
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:retry",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "retry"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "retry_wait"
    assert row["retry_count"] == 1


def test_ambiguous_create_marks_reconcile_required(repo: WebhookRepository):
    adapter = FakeAdapter()
    adapter.create_result = CreateResult(status="ambiguous", error="timeout")
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:amb",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "amb"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "reconcile_required"


def test_fail_closed_when_list_executors_fails(repo: WebhookRepository):
    adapter = FakeAdapter()

    async def _list(*_a, **_k):
        raise RuntimeError("hb down")

    adapter.list_executors = _list  # type: ignore
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:listfail",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "listfail"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "retry_wait"
    assert adapter.creates == []


def test_worker_get_executor_error_does_not_vanish_binding(
    repo: WebhookRepository,
):
    adapter = FakeAdapter()

    async def boom(_server: str, _eid: str):
        raise RuntimeError("detail timeout")

    adapter.get_executor = boom  # type: ignore
    repo.bind_executor(
        request_id="r-mem",
        strategy_id="s1",
        executor_id="mem-1",
        trade_id="t-mem",
        side=1,
    )
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=WebhookSettings(execution_mode="live", lease_ttl_sec=30),
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:detailfail",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "detailfail"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "retry_wait"
    binding = repo.get_binding_by_executor("mem-1")
    assert int(binding["exit_recorded"]) == 0
    assert adapter.creates == []


def test_heartbeat_updated(repo: WebhookRepository):
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30)
    worker = WebhookWorker(
        repo=repo,
        adapter=FakeAdapter(),
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    asyncio.run(worker.process_once())
    hb = repo.get_runtime("worker_heartbeat")
    assert hb is not None
    assert float(hb) > 0


def test_worker_close_and_flip_opens_immediately(repo: WebhookRepository, tmp_path: Path):
    from condor.webhook.adapter import NormalizedExecutor
    from condor.webhook.close_reasons import SIGNAL_FLIP, load_close_reasons

    adapter = FakeAdapter()
    open_long = NormalizedExecutor(
        executor_id="old-long",
        controller_id="tv_webhook_s1",
        status="running",
        trading_pair="BTC-USD",
        side=1,
        amount=0.01,
        created_at=1.0,
    )
    adapter.list_result = [open_long]
    adapter.create_result = CreateResult(status="ok", executor_id="new-short")
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30, max_retries=2)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
        trades_root=tmp_path,
        fetch_positions=AsyncMock(return_value=[]),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:flip",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "flip"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.stops[0] == "old-long"
    assert len(adapter.creates) == 1
    assert adapter.creates[0]["side"] == 2
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "executed"
    assert load_close_reasons(root=tmp_path)["old-long"] == SIGNAL_FLIP


def test_worker_cooldown_blocks_flip(repo: WebhookRepository, tmp_path: Path):
    from condor.webhook.adapter import NormalizedExecutor

    adapter = FakeAdapter()
    adapter.list_result = [
        NormalizedExecutor(
            executor_id="old-long",
            controller_id="tv_webhook_s1",
            status="running",
            trading_pair="BTC-USD",
            side=1,
            amount=0.01,
            created_at=1.0,
        )
    ]
    snap = _strategy_dict()
    snap["cooldown_sec"] = 900
    snap["chart_interval"] = "15"
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30, max_retries=2)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
        trades_root=tmp_path,
        fetch_positions=AsyncMock(return_value=[]),
    )
    repo.set_runtime("cooldown:s1", str(time.time()))
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:cool-flip",
        strategy_snapshot=snap,
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "cool-flip", "interval": "15"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.stops == []
    assert adapter.creates == []
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "retry_wait"
    assert "cooldown" in str(row.get("terminal_error") or "")


def test_worker_cooldown_zero_allows_immediate_flip(repo: WebhookRepository, tmp_path: Path):
    from condor.webhook.adapter import NormalizedExecutor

    adapter = FakeAdapter()
    adapter.list_result = [
        NormalizedExecutor(
            executor_id="old-long",
            controller_id="tv_webhook_s1",
            status="running",
            trading_pair="BTC-USD",
            side=1,
            amount=0.01,
            created_at=1.0,
        )
    ]
    snap = _strategy_dict()
    snap["cooldown_sec"] = 0
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30, max_retries=2)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
        trades_root=tmp_path,
        fetch_positions=AsyncMock(return_value=[]),
    )
    repo.set_runtime("cooldown:s1", str(time.time()))
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:zero-cool-flip",
        strategy_snapshot=snap,
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "zero-flip", "interval": "15"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.stops[0] == "old-long"
    assert len(adapter.creates) == 1


def test_worker_default_flip_does_not_open_while_hl_not_flat(
    repo: WebhookRepository, tmp_path: Path
):
    """Policy A default: no flip_mode in snapshot — stop-close, never OPEN while net is long."""
    from condor.webhook.adapter import NormalizedExecutor

    adapter = FakeAdapter()
    adapter.stops_with_keep: list[tuple[str, bool]] = []

    async def stop_executor(self, server: str, executor_id: str, keep_position: bool = False):
        adapter.stops_with_keep.append((executor_id, keep_position))
        adapter.stops.append(executor_id)
        if adapter.clear_list_after_stop:
            adapter.list_result = [
                ex for ex in adapter.list_result if getattr(ex, "executor_id", None) != executor_id
            ]
        return StopResult(status="ok")

    adapter.stop_executor = stop_executor.__get__(adapter, FakeAdapter)
    adapter.list_result = [
        NormalizedExecutor(
            executor_id="old-long",
            controller_id="tv_webhook_s1",
            status="running",
            trading_pair="BTC-USD",
            side=1,
            amount=0.01,
            created_at=1.0,
        )
    ]
    still_long = [
        {
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "amount": 0.01,
            "side": "LONG",
        }
    ]
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=WebhookSettings(execution_mode="live", lease_ttl_sec=30, max_retries=2),
        get_mid=AsyncMock(return_value=50000.0),
        trades_root=tmp_path,
        fetch_positions=AsyncMock(return_value=still_long),
        flip_timeout_sec=0.2,
        flip_poll_sec=0.05,
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:default-seq",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "default-seq"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.stops_with_keep[0] == ("old-long", False)
    assert adapter.creates == []
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "retry_wait"
    assert "hl_not_flat" in str(row.get("terminal_error") or "")


def test_worker_sequential_flip_waits_for_hl_flat_before_create(
    repo: WebhookRepository, tmp_path: Path
):
    """Policy A: stop-close then wait until HL flat — never OPEN while net is still long."""
    from condor.webhook.adapter import NormalizedExecutor

    adapter = FakeAdapter()
    adapter.clear_list_after_stop = True
    adapter.list_result = [
        NormalizedExecutor(
            executor_id="old-long",
            controller_id="tv_webhook_s1",
            status="running",
            trading_pair="BTC-USD",
            side=1,
            amount=0.01,
            created_at=1.0,
        )
    ]
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30, max_retries=2)
    still_long = [
        {
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "amount": 0.01,
            "side": "LONG",
        }
    ]
    snap = _strategy_dict()
    snap["flip_mode"] = "sequential"
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
        trades_root=tmp_path,
        fetch_positions=AsyncMock(return_value=still_long),
        flip_timeout_sec=0.2,
        flip_poll_sec=0.05,
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:hl-open",
        strategy_snapshot=snap,
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "hl-open"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.stops[0] == "old-long"
    assert adapter.creates == []
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "retry_wait"
    assert "hl_not_flat" in str(row.get("terminal_error") or "")


def test_worker_sequential_flip_creates_after_hl_flat(
    repo: WebhookRepository, tmp_path: Path
):
    from condor.webhook.adapter import NormalizedExecutor

    adapter = FakeAdapter()
    adapter.list_result = [
        NormalizedExecutor(
            executor_id="old-long",
            controller_id="tv_webhook_s1",
            status="running",
            trading_pair="BTC-USD",
            side=1,
            amount=0.01,
            created_at=1.0,
        )
    ]
    snap = _strategy_dict()
    snap["flip_mode"] = "sequential"
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=WebhookSettings(execution_mode="live", lease_ttl_sec=30, max_retries=2),
        get_mid=AsyncMock(return_value=50000.0),
        trades_root=tmp_path,
        fetch_positions=AsyncMock(return_value=[]),
        flip_timeout_sec=1.0,
        flip_poll_sec=0.05,
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:hl-flat",
        strategy_snapshot=snap,
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "hl-flat"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.stops[0] == "old-long"
    assert len(adapter.creates) == 1
    assert repo.get_alert(accepted.request_id)["state"] == "executed"


def test_worker_hl_native_flip_opens_immediately_with_keep_position(
    repo: WebhookRepository, tmp_path: Path
):
    """Policy B: kill manager without close; new OPEN is the HL flatten/reverse."""
    from condor.webhook.adapter import NormalizedExecutor

    adapter = FakeAdapter()
    adapter.stops_with_keep: list[tuple[str, bool]] = []

    async def stop_executor(self, server: str, executor_id: str, keep_position: bool = False):
        adapter.stops_with_keep.append((executor_id, keep_position))
        adapter.stops.append(executor_id)
        if adapter.clear_list_after_stop:
            adapter.list_result = [
                ex for ex in adapter.list_result if getattr(ex, "executor_id", None) != executor_id
            ]
        return StopResult(status="ok")

    adapter.stop_executor = stop_executor.__get__(adapter, FakeAdapter)
    adapter.list_result = [
        NormalizedExecutor(
            executor_id="old-long",
            controller_id="tv_webhook_s1",
            status="running",
            trading_pair="BTC-USD",
            side=1,
            amount=0.01,
            created_at=1.0,
        )
    ]
    snap = _strategy_dict()
    snap["flip_mode"] = "hl_native"
    still_long = [
        {
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "amount": 0.01,
            "side": "LONG",
        }
    ]
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=WebhookSettings(execution_mode="live", lease_ttl_sec=30, max_retries=2),
        get_mid=AsyncMock(return_value=50000.0),
        trades_root=tmp_path,
        fetch_positions=AsyncMock(return_value=still_long),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:hl-native",
        strategy_snapshot=snap,
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "hl-native"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.stops_with_keep[0] == ("old-long", True)
    assert len(adapter.creates) == 1
    assert repo.get_alert(accepted.request_id)["state"] == "executed"


def test_worker_mixed_exposure_stops_opposite_keeps_same_side(
    repo: WebhookRepository, tmp_path: Path
):
    """Stuck hedge: BUY+SELL Active — stop the opposite, do not open a third."""
    from condor.webhook.adapter import NormalizedExecutor

    adapter = FakeAdapter()
    adapter.clear_list_after_stop = False
    adapter.list_result = [
        NormalizedExecutor(
            executor_id="old-long",
            controller_id="tv_webhook_s1",
            status="running",
            trading_pair="BTC-USD",
            side=1,
            amount=0.01,
            created_at=1.0,
        ),
        NormalizedExecutor(
            executor_id="new-short",
            controller_id="tv_webhook_s1",
            status="running",
            trading_pair="BTC-USD",
            side=2,
            amount=0.01,
            created_at=2.0,
        ),
    ]
    settings = WebhookSettings(execution_mode="live", lease_ttl_sec=30, max_retries=2)
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
        trades_root=tmp_path,
        fetch_positions=AsyncMock(return_value=[]),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:mixed",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "mixed"},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert "old-long" in adapter.stops
    assert "new-short" not in adapter.stops
    assert adapter.creates == []
    row = repo.get_alert(accepted.request_id)
    assert row["state"] in {"executed", "rejected"}
    assert row["state"] != "dead_letter"


def test_worker_rejects_stale_queued_alert_by_received_at(repo: WebhookRepository):
    """Regression: queued alert from downtime (no payload timestamp) must NOT fire later."""
    adapter = FakeAdapter()
    settings = WebhookSettings(
        execution_mode="live", lease_ttl_sec=30, stale_alert_age_sec=300
    )
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:stale-queued",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "sell", "symbol": "BTCUSD", "alert_id": "old-queue-1"},
        now=time.time() - 600,
    )
    asyncio.run(worker.process_once())
    assert adapter.creates == []
    assert adapter.stops == []
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "rejected"
    assert "stale_alert" in str(row.get("terminal_error") or "")


def test_worker_rejects_stale_alert_by_iso_alert_id(repo: WebhookRepository):
    """Regression: TradingView {{timenow}} ISO alert_id older than TTL is rejected."""
    adapter = FakeAdapter()
    settings = WebhookSettings(
        execution_mode="live", lease_ttl_sec=30, stale_alert_age_sec=300
    )
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:stale-iso",
        strategy_snapshot=_strategy_dict(),
        payload={
            "action": "sell",
            "symbol": "BTCUSD",
            "alert_id": "2026-10-29T21:00:00Z",
        },
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert adapter.creates == []
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "rejected"
    assert "stale_alert" in str(row.get("terminal_error") or "")


def test_worker_accepts_fresh_iso_alert_id_and_disabled_ttl(repo: WebhookRepository):
    from datetime import datetime, timezone

    adapter = FakeAdapter()
    fresh_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    worker = WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(allowed=True),
        settings=WebhookSettings(
            execution_mode="live", lease_ttl_sec=30, stale_alert_age_sec=300
        ),
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:fresh-iso",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "symbol": "BTCUSD", "alert_id": fresh_iso},
        now=time.time(),
    )
    asyncio.run(worker.process_once())
    assert len(adapter.creates) == 1
    assert repo.get_alert(accepted.request_id)["state"] == "executed"

    # stale_alert_age_sec=0 disables staleness rejection
    adapter2 = FakeAdapter()
    worker2 = WebhookWorker(
        repo=repo,
        adapter=adapter2,
        reconciler=FakeReconciler(allowed=True),
        settings=WebhookSettings(
            execution_mode="live", lease_ttl_sec=30, stale_alert_age_sec=0
        ),
        get_mid=AsyncMock(return_value=50000.0),
    )
    accepted2 = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:ttl-disabled",
        strategy_snapshot=_strategy_dict(),
        payload={
            "action": "sell",
            "symbol": "BTCUSD",
            "alert_id": "2026-10-29T21:00:00Z",
        },
        now=time.time() - 7200,
    )
    asyncio.run(worker2.process_once())
    assert len(adapter2.creates) == 1
    assert repo.get_alert(accepted2.request_id)["state"] == "executed"
