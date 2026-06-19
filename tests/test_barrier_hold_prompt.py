"""Barrier-first position management prompt rules."""

from __future__ import annotations

from condor.trading_agent.prompt_helpers import build_position_rules_section
from condor.trading_agent.prompts import build_tick_enrichments


def test_position_rules_when_open():
    section = build_position_rules_section(True)
    assert section is not None
    assert "[POSITION RULES]" in section
    assert "15m TT" in section
    assert "outcome=DISCRETIONARY" in section


def test_position_rules_omitted_when_flat():
    assert build_position_rules_section(False) is None


def test_enrichments_include_position_rules():
    sections = build_tick_enrichments(
        {"leverage": 30},
        {"market_snapshot": "atr_pct: 0.3%", "target_trend": "15m: BULLISH"},
        position_open=True,
    )
    assert any("[POSITION RULES]" in s for s in sections)
