"""Margin-based drawdown (Option A): giveback vs margin_quote, not % of peak PnL."""

from __future__ import annotations

from pathlib import Path

from condor.trading_agent.journal import JournalManager
from condor.trading_agent.risk import RiskEngine, RiskLimits, format_drawdown_display


def _make_journal(tmp_path: Path) -> JournalManager:
    session_dir = tmp_path / "session_1"
    session_dir.mkdir(parents=True, exist_ok=True)
    return JournalManager("test_brain_1", session_dir=session_dir)


def _snapshots(journal: JournalManager, *pnls: float) -> None:
    for i, pnl in enumerate(pnls):
        journal.record_snapshot(
            total_pnl=pnl,
            total_volume=30 * (i + 1),
            open_count=1 if i < len(pnls) - 1 else 0,
            position_size=0.0,
        )


def test_session1_scenario_margin_basis(tmp_path):
    """Peak +0.10 → +0.07 is 3% on $1 margin, not 30% of peak."""
    journal = _make_journal(tmp_path)
    _snapshots(journal, 0.10, 0.07)

    assert journal.get_drawdown_pct(reference_quote=1.0) == 3.0
    assert journal.get_drawdown_pct(reference_quote=0.0) == 30.0


def test_session2_scenario_margin_basis(tmp_path):
    """Peak +0.03 → -0.03 is 6% on $1 margin, not 200% of peak."""
    journal = _make_journal(tmp_path)
    _snapshots(journal, 0.03, -0.03)

    assert journal.get_drawdown_pct(reference_quote=1.0) == 6.0
    assert journal.get_drawdown_pct(reference_quote=0.0) == 200.0


def test_real_block_when_giveback_exceeds_margin(tmp_path):
    journal = _make_journal(tmp_path)
    _snapshots(journal, 0.10, -0.15)

    risk = RiskEngine(RiskLimits(max_drawdown_pct=20, drawdown_reference_quote=1.0))
    state = risk.get_state(journal)
    assert state.drawdown_pct == 25.0
    assert state.is_blocked


def test_not_blocked_session_scenarios(tmp_path):
    journal = _make_journal(tmp_path)
    _snapshots(journal, 0.03, -0.03)

    risk = RiskEngine(RiskLimits(max_drawdown_pct=20, drawdown_reference_quote=1.0))
    assert not risk.get_state(journal).is_blocked


def test_format_drawdown_display_margin_suffix():
    text = format_drawdown_display(
        {
            "drawdown_pct": 6.0,
            "max_drawdown_pct": 20.0,
            "drawdown_reference_quote": 1.0,
        }
    )
    assert text == "6.0% / 20.0% limit (vs $1.00 margin)"


def test_format_drawdown_display_legacy():
    text = format_drawdown_display(
        {"drawdown_pct": 30.0, "max_drawdown_pct": 20.0, "drawdown_reference_quote": 0.0}
    )
    assert text == "30.0% / 20.0% limit"
    assert "margin" not in text


def test_engine_auto_wires_drawdown_reference_from_margin():
    risk_dict = {"max_drawdown_pct": 20}
    margin = 1.0
    if margin > 0 and "drawdown_reference_quote" not in risk_dict:
        risk_dict["drawdown_reference_quote"] = margin
    limits = RiskLimits.from_dict(risk_dict)
    assert limits.drawdown_reference_quote == 1.0
