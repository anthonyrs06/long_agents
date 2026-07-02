"""Blocked-session circuit breaker: stop the loop after N consecutive blocked ticks.

Session fable_ha_cursor_brain_2 burned 78 blocked ticks / 7 hours after the
drawdown breaker fired — the engine kept ticking a dead session and pinged a
notification every 5 minutes. The circuit breaker self-stops the session and
throttles the interim notifications.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from condor.trading_agent.engine import (
    BLOCKED_NOTIFY_EVERY,
    DEFAULT_STOP_AFTER_BLOCKED_TICKS,
    TickEngine,
)
from condor.trading_agent.journal import JournalManager
from condor.trading_agent.risk import RiskEngine, RiskLimits


def _make_engine(tmp_path: Path, config: dict | None = None) -> TickEngine:
    engine = TickEngine.__new__(TickEngine)
    session_dir = tmp_path / "session_1"
    session_dir.mkdir(parents=True, exist_ok=True)
    engine.journal = JournalManager("cb_test_brain_1", session_dir=session_dir)
    engine.config = {"execution_mode": "loop", **(config or {})}
    engine.agent_id = "cb_test_brain_1"
    engine.is_experiment = False
    engine._running = True
    engine._consecutive_blocked_ticks = 0
    engine._last_skill_data = {
        "total_pnl": -0.13, "total_volume": 119, "open_count": 0,
        "executors": [], "total_exposure": 0.0,
    }
    engine._prev_open_count = 0
    engine._notifications = []

    async def _notify(msg: str) -> None:
        engine._notifications.append(msg)

    engine._notify = _notify
    return engine


def _blocked_state():
    journal_like = RiskEngine(RiskLimits(max_drawdown_pct=20, drawdown_reference_quote=1.0))
    # Build a real blocked RiskState via a journal with a 22% giveback
    return journal_like


def _make_blocked_risk_state(journal: JournalManager):
    journal.record_snapshot(total_pnl=0.09, total_volume=60, open_count=0, position_size=0)
    journal.record_snapshot(total_pnl=-0.13, total_volume=119, open_count=0, position_size=0)
    risk = RiskEngine(RiskLimits(max_drawdown_pct=20, drawdown_reference_quote=1.0))
    state = risk.get_state(journal)
    assert state.is_blocked
    return state


def test_stops_after_configured_blocked_ticks(tmp_path):
    engine = _make_engine(tmp_path, {"stop_after_blocked_ticks": 3})
    state = _make_blocked_risk_state(engine.journal)
    metrics = {"total_pnl": -0.13, "open_count": 0}

    async def _run():
        results = []
        for _ in range(3):
            results.append(await engine._handle_blocked_tick(state, metrics))
        return results

    results = asyncio.run(_run())
    assert results == [False, False, True]
    assert engine._running is False
    # Final summary marks the session stopped, not merely blocked
    summary = engine.journal.read_summary()
    assert "circuit breaker" in summary.lower()
    # Loud final notification present
    assert any("circuit breaker" in n.lower() for n in engine._notifications)


def test_counter_resets_on_unblocked_tick(tmp_path):
    engine = _make_engine(tmp_path, {"stop_after_blocked_ticks": 3})
    state = _make_blocked_risk_state(engine.journal)
    metrics = {"total_pnl": -0.13, "open_count": 0}

    async def _run():
        await engine._handle_blocked_tick(state, metrics)
        await engine._handle_blocked_tick(state, metrics)
        engine._consecutive_blocked_ticks = 0  # simulates an unblocked tick reset
        return await engine._handle_blocked_tick(state, metrics)

    stopped = asyncio.run(_run())
    assert stopped is False
    assert engine._running is True


def test_block_notifications_throttled(tmp_path):
    engine = _make_engine(tmp_path, {"stop_after_blocked_ticks": 100})
    state = _make_blocked_risk_state(engine.journal)
    metrics = {"total_pnl": -0.13, "open_count": 0}

    async def _run():
        for _ in range(BLOCKED_NOTIFY_EVERY * 2):
            await engine._handle_blocked_tick(state, metrics)

    asyncio.run(_run())
    # First block notifies immediately, then only every BLOCKED_NOTIFY_EVERY ticks
    assert len(engine._notifications) == 3  # tick 1, tick N, tick 2N


def test_default_threshold_enabled(tmp_path):
    engine = _make_engine(tmp_path)  # no explicit config
    state = _make_blocked_risk_state(engine.journal)
    metrics = {"total_pnl": -0.13, "open_count": 0}

    async def _run():
        for _ in range(DEFAULT_STOP_AFTER_BLOCKED_TICKS):
            if await engine._handle_blocked_tick(state, metrics):
                return True
        return False

    assert asyncio.run(_run()) is True


def test_zero_threshold_disables_breaker(tmp_path):
    engine = _make_engine(tmp_path, {"stop_after_blocked_ticks": 0})
    state = _make_blocked_risk_state(engine.journal)
    metrics = {"total_pnl": -0.13, "open_count": 0}

    async def _run():
        for _ in range(DEFAULT_STOP_AFTER_BLOCKED_TICKS + 5):
            if await engine._handle_blocked_tick(state, metrics):
                return True
        return False

    assert asyncio.run(_run()) is False
    assert engine._running is True
