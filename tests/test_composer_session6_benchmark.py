"""Read-only benchmark: Opus session_6 selectivity baseline for Composer dry-run comparison."""

from __future__ import annotations

import re
from pathlib import Path

SESSION6_JOURNAL = (
    Path(__file__).resolve().parents[1]
    / "trading_agents/opus_btc_perp_brain/sessions/session_6/journal.md"
)


def test_session6_journal_exists_for_benchmark():
    assert SESSION6_JOURNAL.exists(), "Opus session_6 journal required as read-only benchmark"


def test_session6_flat_participation_baseline():
    """Session 6: high FLAT/HOLD rate — Composer dry-run should match order of magnitude."""
    text = SESSION6_JOURNAL.read_text(encoding="utf-8")
    ticks = len(re.findall(r"tick#\d+", text))
    assert ticks >= 400, f"expected 400+ ticks in session_6, got {ticks}"
    flatish = len(
        re.findall(
            r"FLAT|HOLD|cause=CONFLICT",
            text,
            re.IGNORECASE,
        )
    )
    rate = flatish / max(ticks, 1)
    assert rate > 0.5, f"session_6 flat/hold rate unexpectedly low: {rate:.2%}"
