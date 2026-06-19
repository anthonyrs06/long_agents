"""ATR-derived stop-loss floor guidance."""

from __future__ import annotations

import pytest

from condor.trading_agent.prompt_helpers import (
    build_sl_guidance_section,
    compute_min_sl_fraction,
    parse_atr_pct_from_snapshot,
)

SNAPSHOT = """
### 15m indicators
rsi_14: 55.00
ema_9: 62000.00  ema_21: 61800.00  cross: BULLISH (9>21)
atr_14: 310.00  atr_pct: 0.500%
"""


def test_parse_atr_pct():
    assert parse_atr_pct_from_snapshot(SNAPSHOT, "15m") == pytest.approx(0.005)


def test_min_sl_fraction_uses_atr_floor():
    min_sl, tight, wide = compute_min_sl_fraction(30, 0.005)
    assert tight == pytest.approx(0.10 / 30)
    assert wide == pytest.approx(0.20 / 30)
    assert min_sl >= tight
    assert min_sl == pytest.approx(min(wide, 0.005 * 1.2))


def test_sl_guidance_section_includes_recommendation():
    section = build_sl_guidance_section({"leverage": 30}, SNAPSHOT)
    assert "[SL GUIDANCE]" in section
    assert "0.006667" in section or "0.006" in section
    assert "wide SL" in section
