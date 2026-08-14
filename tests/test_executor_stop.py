"""TDD: stop must resolve IDs, treat 404 as gone, and retry while still Active."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from condor.fetchers.executors import (
    ensure_executor_stopped,
    executor_is_active,
    resolve_executor_id,
    stop_executor,
)
from condor.web.routes.executors import _build_executor_info


def test_executor_is_active_false_for_terminated_failed():
    assert executor_is_active(None) is False
    assert executor_is_active({"status": "TERMINATED", "is_active": False}) is False
    assert executor_is_active({"status": "terminated", "close_type": "FAILED"}) is False
    assert executor_is_active({"status": "RUNNING", "is_active": True}) is True
    assert executor_is_active({"status": "SHUTTING_DOWN"}) is True


def test_build_executor_info_does_not_map_failed_close_as_active():
    info = _build_executor_info(
        {
            "id": "AE8g9jm2JirQHCNqENBnuM5fWmPJDkbEpy8TqqTUmzjp",
            "status": "TERMINATED",
            "is_active": False,
            "close_type": "FAILED",
            "config": {"type": "position_executor", "trading_pair": "BTC-USD"},
        }
    )
    assert info is not None
    assert info.status == "terminated"


def test_build_info_forces_terminated_when_is_active_false():
    info = _build_executor_info(
        {
            "id": "ghost",
            "status": "RUNNING",
            "is_active": False,
            "close_type": "FAILED",
            "config": {"type": "position_executor"},
        }
    )
    assert info is not None
    assert info.status == "terminated"


class _FakeExecutors:
    def __init__(self) -> None:
        self.stops: list[tuple[str, bool]] = []
        self.by_id: dict[str, dict[str, Any]] = {
            "AE8g9jm2JirQHCNqENBnuM5fWmPJDkbEpy8TqqTUmzjp": {
                "id": "AE8g9jm2JirQHCNqENBnuM5fWmPJDkbEpy8TqqTUmzjp",
                "status": "RUNNING",
                "is_active": True,
            },
            "DRKSgmoxxdFwLQRjwTFG8F9Vx2BTCML7wGPnMR3wXzET": {
                "id": "DRKSgmoxxdFwLQRjwTFG8F9Vx2BTCML7wGPnMR3wXzET",
                "status": "TERMINATED",
                "is_active": False,
                "close_type": "FAILED",
            },
        }
        self.stop_keeps_running_until = 0
        self._stop_hits: dict[str, int] = {}

    async def stop_executor(self, executor_id: str, keep_position: bool = False):
        self.stops.append((executor_id, keep_position))
        if executor_id not in self.by_id:
            raise RuntimeError("404, message='Executor not found'")
        self._stop_hits[executor_id] = self._stop_hits.get(executor_id, 0) + 1
        if self._stop_hits[executor_id] <= self.stop_keeps_running_until and not keep_position:
            return {"status": "stopping", "executor_id": executor_id}
        self.by_id[executor_id] = {
            **self.by_id[executor_id],
            "status": "TERMINATED",
            "is_active": False,
        }
        return {"status": "stopping", "executor_id": executor_id}

    async def get_executor(self, executor_id: str):
        if executor_id not in self.by_id:
            raise RuntimeError("404 not found")
        return self.by_id[executor_id]

    async def search_executors(self, **_kwargs):
        return list(self.by_id.values())


class _FakeClient:
    def __init__(self, executors: _FakeExecutors) -> None:
        self.executors = executors


def test_stop_404_is_already_stopped():
    client = _FakeClient(_FakeExecutors())

    result = asyncio.run(stop_executor(client, "missing-id", keep_position=False))
    assert result["status"] == "ok"
    assert result.get("already_stopped") is True


def test_resolve_prefix_to_full_id():
    client = _FakeClient(_FakeExecutors())
    full = asyncio.run(resolve_executor_id(client, "AE8g9jm2"))
    assert full == "AE8g9jm2JirQHCNqENBnuM5fWmPJDkbEpy8TqqTUmzjp"


def test_ensure_stopped_retries_while_still_active_then_force_keeps_position():
    hb = _FakeExecutors()
    hb.stop_keeps_running_until = 99
    client = _FakeClient(hb)

    result = asyncio.run(
        ensure_executor_stopped(
            client,
            "AE8g9jm2",
            keep_position=False,
            attempts=4,
            delay_sec=0,
        )
    )
    assert result["status"] in {"ok", "stopping"}
    assert hb.stops[0][1] is False
    assert any(keep is True for _eid, keep in hb.stops)
    assert executor_is_active(hb.by_id["AE8g9jm2JirQHCNqENBnuM5fWmPJDkbEpy8TqqTUmzjp"]) is False
