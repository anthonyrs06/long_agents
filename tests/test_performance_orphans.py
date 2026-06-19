"""Orphan executor filtering in performance aggregation."""

from __future__ import annotations

from condor.trading_agent.performance import _build_perf_from_rows


def test_orphan_excluded_from_running_rollup():
    healthy = {
        "id": "ex-healthy",
        "status": "RUNNING",
        "is_orphan": False,
        "is_infra_close": False,
        "pnl": 10.0,
        "volume": 100.0,
        "fees": 0.0,
        "entry_price": 62000.0,
        "controller_id": "opus_4",
    }
    orphan = {
        "id": "ex-orphan",
        "status": "RUNNING",
        "is_orphan": True,
        "is_infra_close": False,
        "pnl": 999.0,
        "volume": 0.0,
        "fees": 0.0,
        "entry_price": 0.0,
        "controller_id": "",
    }

    perf = _build_perf_from_rows("opus_4", [healthy, orphan])
    assert perf.open_count == 1
    assert perf.orphan_count == 1
    assert perf.unrealized_pnl == 10.0
    assert len(perf.executors) == 1
    assert perf.orphan_ids == ["ex-orphan"]
