"""Regression tests for journal writes from dry-run (experiment) agents.

Prior dry runs all failed journal writes with "no journal available for this
agent": experiment agent_ids (slug_eN) have no session dir, so the MCP
journal tool rejected every write — including learnings, which live at the
agent level and should persist across sessions and experiments.
"""

from __future__ import annotations

import pytest

import condor.trading_agent.journal as journal_mod
from condor.trading_agent.journal import LEARNINGS_TEMPLATE
from mcp_servers.condor.server import _local_journal_write


@pytest.fixture
def agent_dir(tmp_path, monkeypatch):
    """Point the journal data root at a tmp dir with one agent in it."""
    monkeypatch.setattr(journal_mod, "_DATA_ROOT", tmp_path)
    d = tmp_path / "myagent"
    d.mkdir()
    (d / "learnings.md").write_text(LEARNINGS_TEMPLATE)
    return d


def test_experiment_learning_write_persists(agent_dir):
    result = _local_journal_write({
        "agent_id": "myagent_e1",
        "entry_type": "learning",
        "text": "spread blows out around funding time",
        "category": "market",
    })
    assert result.get("written") is True
    assert "error" not in result
    content = (agent_dir / "learnings.md").read_text()
    assert "spread blows out around funding time" in content


def test_experiment_action_write_is_graceful_noop(agent_dir):
    result = _local_journal_write({
        "agent_id": "myagent_e1",
        "entry_type": "action",
        "text": "FLAT — regime gate: CHOP",
    })
    # Not an error: the experiment snapshot captures actions; the agent
    # should not see a failure every dry-run tick.
    assert "error" not in result
    assert result.get("written") is False
    assert "note" in result


def test_experiment_write_does_not_create_session_dirs(agent_dir):
    _local_journal_write({
        "agent_id": "myagent_e1",
        "entry_type": "learning",
        "text": "another insight",
        "category": "execution",
    })
    # No stray session/journal artifacts for experiments
    assert not (agent_dir / "sessions").exists()
    assert not (agent_dir.parent / "myagent_e1").exists()


def test_unknown_agent_still_errors(agent_dir):
    result = _local_journal_write({
        "agent_id": "nonexistent_e1",
        "entry_type": "learning",
        "text": "x",
    })
    assert "error" in result


def test_session_action_write_unaffected(agent_dir):
    session_dir = agent_dir / "sessions" / "session_1"
    session_dir.mkdir(parents=True)
    result = _local_journal_write({
        "agent_id": "myagent_1",
        "entry_type": "action",
        "text": "opened LONG",
        "tick": 3,
    })
    assert result.get("written") is True
    assert "opened LONG" in (session_dir / "journal.md").read_text()
