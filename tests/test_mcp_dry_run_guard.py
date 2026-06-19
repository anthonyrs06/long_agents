"""Transport-layer execution_mode enforcement for the hummingbot MCP server.

Bug history (opus_brain_review.md S4 / P0#4): the reviewed run was LIVE while
`agent.md` defaults to dry_run, because `execution_mode` was enforced ONLY in the
permission callback (risk.py) — the MCP transport ignored it and always spawned
with live credentials. A single misclassified/renamed mutating tool would reach
the live exchange. dry_run must be a real sandbox: the transport itself refuses
mutating exchange calls, so the callback is defense-in-depth, not the only line.
"""

from __future__ import annotations

import types

import pytest

from mcp_servers.hummingbot_api.middleware import dry_run_guard
from mcp_servers.hummingbot_api.settings import settings


@pytest.fixture
def mode():
    original = getattr(settings, "execution_mode", "loop")
    yield lambda m: setattr(settings, "execution_mode", m)
    settings.execution_mode = original


def test_dry_run_blocks_executor_create(mode):
    mode("dry_run")
    msg = dry_run_guard("manage_executors", "create")
    assert msg is not None and "dry_run" in msg.lower()


def test_dry_run_blocks_executor_stop(mode):
    mode("dry_run")
    assert dry_run_guard("manage_executors", "stop") is not None


def test_dry_run_allows_read_actions(mode):
    mode("dry_run")
    assert dry_run_guard("manage_executors", "search") is None
    assert dry_run_guard("manage_executors", "positions_summary") is None
    assert dry_run_guard("manage_executors", "performance_report") is None


def test_loop_mode_allows_everything(mode):
    mode("loop")
    assert dry_run_guard("manage_executors", "create") is None
    assert dry_run_guard("set_account_position_mode_and_leverage", None) is None


def test_dry_run_blocks_leverage_change(mode):
    mode("dry_run")
    # No action arg -> the whole tool mutates exchange state.
    assert dry_run_guard("set_account_position_mode_and_leverage", None) is not None


def test_dry_run_blocks_bot_and_controller_mutations(mode):
    mode("dry_run")
    assert dry_run_guard("manage_bots", "deploy") is not None
    assert dry_run_guard("manage_controllers", "upsert") is not None
    assert dry_run_guard("manage_bots", "status") is None
    assert dry_run_guard("manage_controllers", "list") is None


def test_transport_passes_execution_mode_flag(monkeypatch):
    # Patch the real config_manager's resolver so the (heavy) module graph that
    # handlers/ imports at load time stays intact.
    import config_manager

    from handlers.agents._shared import build_mcp_servers_for_agent

    server = {"host": "localhost", "port": 8000, "username": "u", "password": "p"}
    cm = types.SimpleNamespace(get_server=lambda name: server)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda: cm)

    servers = build_mcp_servers_for_agent(
        "srv", user_id=1, chat_id=1, agent_slug="opus", execution_mode="dry_run"
    )
    hb = next(s for s in servers if s["name"] == "mcp-hummingbot")
    args = hb["args"]
    assert "--execution-mode" in args
    assert args[args.index("--execution-mode") + 1] == "dry_run"
