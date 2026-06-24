"""Observe-only bookkeeping while drawdown-blocked (P0 latch fix)."""

from __future__ import annotations

from pathlib import Path

from condor.trading_agent.engine import TickEngine
from condor.trading_agent.journal import JournalManager
from condor.trading_agent.risk import RiskEngine, RiskLimits


def _make_journal(tmp_path: Path) -> JournalManager:
    session_dir = tmp_path / "session_1"
    session_dir.mkdir(parents=True, exist_ok=True)
    return JournalManager("test_brain_1", session_dir=session_dir)


def test_drawdown_clears_when_observe_snapshot_updates(tmp_path):
    journal = _make_journal(tmp_path)
    journal.record_snapshot(total_pnl=0.10, total_volume=30, open_count=1, position_size=0)
    journal.record_snapshot(total_pnl=-0.15, total_volume=30, open_count=1, position_size=0)

    risk = RiskEngine(RiskLimits(max_drawdown_pct=20, drawdown_reference_quote=1.0))
    blocked = risk.get_state(journal)
    assert blocked.is_blocked
    assert "25.0%" in blocked.block_reason

    journal.record_snapshot(total_pnl=0.05, total_volume=60, open_count=0, position_size=0)
    cleared = risk.get_state(journal)
    assert not cleared.is_blocked


def test_legacy_drawdown_still_blocks_on_pnl_peak_pct(tmp_path):
    journal = _make_journal(tmp_path)
    journal.record_snapshot(total_pnl=0.03, total_volume=30, open_count=1, position_size=0)
    journal.record_snapshot(total_pnl=-0.03, total_volume=30, open_count=1, position_size=0)

    risk = RiskEngine(RiskLimits(max_drawdown_pct=20, drawdown_reference_quote=0.0))
    blocked = risk.get_state(journal)
    assert blocked.is_blocked
    assert "200.0%" in blocked.block_reason


def test_apply_live_journal_metrics_detects_trade_close(tmp_path):
    engine = TickEngine.__new__(TickEngine)
    engine.journal = _make_journal(tmp_path)
    engine._prev_open_count = 1
    engine._last_skill_data = {
        "total_pnl": 0.09,
        "total_volume": 60,
        "open_count": 0,
        "executors": [],
        "total_exposure": 0.0,
    }

    metrics = engine._apply_live_journal_metrics(tick_for_trade_close=42)

    assert metrics["total_pnl"] == 0.09
    assert metrics["open_count"] == 0
    assert engine._prev_open_count == 0
    decisions = engine.journal._get_section("Decisions")
    assert "TRADE_CLOSED" in decisions
    assert "open_count 1->0" in decisions
    snapshots = engine.journal._get_section("Snapshots")
    assert "pnl=$+0.09" in snapshots


def test_blocked_observe_path_unblocks_engine(tmp_path):
    """Simulate blocked tick observe refresh then risk re-check (margin basis)."""
    engine = TickEngine.__new__(TickEngine)
    engine.journal = _make_journal(tmp_path)
    engine.journal.record_snapshot(total_pnl=0.10, total_volume=30, open_count=1, position_size=0)
    engine.journal.record_snapshot(total_pnl=-0.25, total_volume=30, open_count=1, position_size=0)

    risk = RiskEngine(RiskLimits(max_drawdown_pct=20, drawdown_reference_quote=1.0))
    assert risk.get_state(engine.journal).is_blocked

    engine._last_skill_data = {
        "total_pnl": 0.04,
        "total_volume": 60,
        "open_count": 0,
        "executors": [],
        "total_exposure": 0.0,
    }
    engine._apply_live_journal_metrics()

    assert not risk.get_state(engine.journal).is_blocked
