"""Regression tests: journal append_action infers the tick number when the
caller omits it.

Bug history: session 3 (fresh managed conversation) stopped passing tick= to
trading_agent_journal_write, so every decision line was written as **#0** and
the UI rendered an ERR badge for perfectly healthy FLAT decisions.
"""

from __future__ import annotations

from condor.trading_agent.journal import JournalManager


def _journal(tmp_path) -> JournalManager:
    session_dir = tmp_path / "session_1"
    session_dir.mkdir(parents=True)
    return JournalManager(
        "test_agent_1",
        strategy_name="Test",
        session_dir=session_dir,
        agent_dir=tmp_path,
    )


def _decisions(jm: JournalManager) -> str:
    return jm._get_section("Decisions")


def test_explicit_tick_is_used(tmp_path):
    jm = _journal(tmp_path)
    jm.append_action(7, "Tick 7: FLAT", "gate")
    assert "- **#7**" in _decisions(jm)


def test_tick_inferred_from_text_prefix(tmp_path):
    jm = _journal(tmp_path)
    jm.append_action(0, "Tick 49: FLAT — regime gate: CHOP", "gate")
    assert "- **#49**" in _decisions(jm)
    assert "- **#0**" not in _decisions(jm)


def test_tick_inferred_from_text_case_insensitive_hash(tmp_path):
    jm = _journal(tmp_path)
    jm.append_action(0, "tick #12: HOLD — position open", "")
    assert "- **#12**" in _decisions(jm)


def test_tick_falls_back_to_journal_counter(tmp_path):
    jm = _journal(tmp_path)
    jm.record_tick("one")
    jm.record_tick("two")
    # In-progress tick = recorded ticks + 1
    jm.append_action(0, "FLAT — no tick mentioned", "")
    assert "- **#3**" in _decisions(jm)


def test_text_number_not_at_prefix_is_ignored(tmp_path):
    jm = _journal(tmp_path)
    jm.append_action(0, "FLAT — price 63449, see Tick 5 notes", "")
    # Falls back to counter (0 ticks recorded -> #1), not the embedded number
    assert "- **#1**" in _decisions(jm)
