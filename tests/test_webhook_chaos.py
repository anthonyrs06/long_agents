"""T-08 / T-12 chaos & shadow drills for durable webhook inbox."""

from __future__ import annotations

import asyncio
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from condor.webhook.adapter import CreateResult, StopResult
from condor.webhook.backup import run_backup, verify_backup
from condor.webhook.config import WebhookSettings
from condor.webhook.repository import WebhookRepository
from condor.webhook.worker import WebhookWorker


class FakeAdapter:
    def __init__(self) -> None:
        self.creates: list[dict[str, Any]] = []
        self.stops: list[str] = []
        self.create_result = CreateResult(status="ok", executor_id="ex1")
        self.list_result: list = []

    async def list_executors(self, server: str, controller_id: str):
        return list(self.list_result)

    async def get_executor(self, server: str, executor_id: str):
        return None

    async def create_executor(self, server: str, account_name: str, config: dict[str, Any]):
        self.creates.append(config)
        return self.create_result

    async def stop_executor(self, server: str, executor_id: str, keep_position: bool = False):
        self.stops.append(executor_id)
        return StopResult(status="ok")


class FakeReconciler:
    @property
    def consumption_allowed(self) -> bool:
        return True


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


def _worker(
    repo: WebhookRepository,
    adapter: FakeAdapter,
    *,
    mode: str = "live",
    **settings_kw: Any,
) -> WebhookWorker:
    settings = WebhookSettings(execution_mode=mode, lease_ttl_sec=30, **settings_kw)
    return WebhookWorker(
        repo=repo,
        adapter=adapter,
        reconciler=FakeReconciler(),
        settings=settings,
        get_mid=AsyncMock(return_value=50000.0),
    )


def test_concurrent_duplicate_accept_one_row(repo: WebhookRepository):
    def _accept(_: int):
        return repo.accept_alert(
            strategy_id="s1",
            idempotency_key="s1:dup",
            strategy_snapshot=_strategy_dict(),
            payload={"action": "buy", "alert_id": "dup"},
            now=time.time(),
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_accept, range(8)))

    assert sum(1 for r in results if not r.duplicate) == 1
    assert repo.count_alerts(strategy_id="s1") == 1
    request_ids = {r.request_id for r in results}
    assert len(request_ids) == 1


def test_crash_after_accept_new_worker_processes(repo: WebhookRepository):
    accepted = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:crash",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "crash"},
        now=time.time(),
    )
    # Simulate process crash: drop the first worker without processing.
    adapter = FakeAdapter()
    restarted = _worker(repo, adapter, mode="live")
    processed = asyncio.run(restarted.process_once())
    assert processed == 1
    row = repo.get_alert(accepted.request_id)
    assert row["state"] == "executed"
    assert len(adapter.creates) == 1


def test_shadow_mode_buy_and_sell_zero_creates(repo: WebhookRepository):
    adapter = FakeAdapter()
    worker = _worker(repo, adapter, mode="shadow")
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:buy",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "buy"},
        now=1.0,
    )
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:sell",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "sell", "alert_id": "sell"},
        now=2.0,
    )
    asyncio.run(worker.process_once())
    asyncio.run(worker.process_once())
    assert adapter.creates == []
    assert adapter.stops == []
    assert repo.count_alerts(strategy_id="s1") == 2
    events = repo.list_activity(strategy_id="s1", limit=10)
    states = {e["state"] for e in events if e.get("event") == "alert"}
    assert states == {"executed"}


def test_ambiguous_create_never_double_creates(repo: WebhookRepository):
    adapter = FakeAdapter()
    adapter.create_result = CreateResult(status="ambiguous", error="timeout")
    adapter.list_result = []
    # Large grace so worker does not carefully resubmit within this test.
    worker = _worker(repo, adapter, mode="live", ambiguous_create_grace_sec=3600.0)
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
    assert len(adapter.creates) == 1


def test_restore_drill_backup_verify_roundtrip(repo: WebhookRepository, tmp_path: Path):
    first = repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:before",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "buy", "alert_id": "before"},
        now=1.0,
    )
    backup_path = run_backup(repo, tmp_path / "backups")
    assert verify_backup(backup_path)

    # New alerts after backup must not appear in restored snapshot.
    repo.accept_alert(
        strategy_id="s1",
        idempotency_key="s1:after",
        strategy_snapshot=_strategy_dict(),
        payload={"action": "sell", "alert_id": "after"},
        now=2.0,
    )
    assert repo.count_alerts(strategy_id="s1") == 2

    restored_path = tmp_path / "restored" / "webhooks.db"
    restored_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backup_path, restored_path)
    assert verify_backup(restored_path)

    restored = WebhookRepository(restored_path)
    restored.open()
    try:
        assert restored.count_alerts(strategy_id="s1") == 1
        assert restored.get_alert(first.request_id) is not None
        assert restored.get_alert(first.request_id)["idempotency_key"] == "s1:before"
    finally:
        restored.close()
