"""TT conflict regime detection and prompt injection."""

from __future__ import annotations

from condor.trading_agent.prompt_helpers import build_regime_conflict_section, detect_tt_regime
from condor.trading_agent.prompts import build_tick_enrichments

CONFLICT_TT = """
5m: BEARISH for 4 bars | flip this bar: no
15m: BULLISH for 6 bars | flip this bar: no
1h: BEARISH for 12 bars | flip this bar: no
"""

MIXED_SNAPSHOT = """
momentum_15m: -0.200%
momentum_30m: -0.150%
### 15m indicators
ema_9: 62000.00  ema_21: 62100.00  cross: BEARISH (9<21)
atr_pct: 0.400%
"""


def test_detect_tt_timeframe_conflict():
    info = detect_tt_regime(CONFLICT_TT, "")
    assert info["regime"] == "CONFLICT"
    assert info["tt_15m"] == "BULLISH"


def test_conflict_block_in_enrichments():
    sections = build_tick_enrichments(
        {"leverage": 30},
        {"target_trend": CONFLICT_TT, "market_snapshot": MIXED_SNAPSHOT},
        position_open=False,
        conflict_streak=2,
        regime_unchanged=True,
    )
    joined = "\n".join(sections)
    assert "[REGIME: CONFLICT]" in joined
    assert "cause=CONFLICT" in joined
    assert "do NOT re-derive" in joined


def test_build_regime_conflict_section_none_when_aligned():
    info = detect_tt_regime(
        "5m: BULLISH\n15m: BULLISH\n1h: BULLISH",
        "momentum_15m: +0.300%\nmomentum_30m: +0.250%\n### 15m\ncross: BULLISH (9>21)",
    )
    assert build_regime_conflict_section(info) is None
