"""Armed-entry LEAD-UP reminder in tick enrichments."""

from __future__ import annotations

from condor.trading_agent.prompt_helpers import build_armed_entry_reminder, leadup_is_actionable
from condor.trading_agent.prompts import build_tick_enrichments

LEADUP_TT = """
5m: BULLISH for 3 bars | flip this bar: no
15m: BULLISH for 8 bars | flip this bar: no
15m LEAD-UP (provisional, bar 72% elapsed): would flip SELL | trigger 62100.0 | live 62050.0 (+0.08% to flip) | APPROACHING (vel +0.120%/bar) | provisional SELL cross: no
"""


def test_leadup_actionable():
    assert leadup_is_actionable(LEADUP_TT) is True


def test_armed_entry_reminder_in_enrichments():
    sections = build_tick_enrichments(
        {"leverage": 30},
        {"target_trend": LEADUP_TT, "market_snapshot": "### 15m\natr_pct: 0.400%"},
        position_open=False,
    )
    joined = "\n".join(sections)
    assert "ARMED ENTRY REMINDER" in joined
