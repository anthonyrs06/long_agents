"""Tests for routing agent_key 'claude-managed' through TickEngine and prompts."""

from __future__ import annotations

import asyncio
import sys
import types

from condor.acp.managed_agent_client import ManagedAgentClient
from condor.trading_agent.engine import TickEngine
from condor.trading_agent.prompts import (
    build_managed_system_prompt,
    build_managed_tick_prompt,
)
from condor.trading_agent.strategy import Strategy


def _install_fake_handlers(monkeypatch):
    shared = types.ModuleType("handlers.agents._shared")
    shared.build_mcp_servers_for_agent = lambda *a, **k: []
    shared.build_mcp_servers_for_session = lambda *a, **k: []
    shared.get_project_dir = lambda: "."
    shared.is_dangerous_tool_call = lambda *a, **k: False
    handlers_pkg = types.ModuleType("handlers")
    agents_pkg = types.ModuleType("handlers.agents")
    handlers_pkg.agents = agents_pkg
    agents_pkg._shared = shared
    monkeypatch.setitem(sys.modules, "handlers", handlers_pkg)
    monkeypatch.setitem(sys.modules, "handlers.agents", agents_pkg)
    monkeypatch.setitem(sys.modules, "handlers.agents._shared", shared)


def _make_strategy() -> Strategy:
    return Strategy(
        id="test12345678",
        name="Managed Routing Test Agent Nonexistent",
        description="test",
        agent_key="claude-managed",
        instructions="Trade BTC perps. Avoid chop.",
    )


def _make_engine(config: dict) -> TickEngine:
    base = {"execution_mode": "dry_run", "risk_limits": {}}
    base.update(config)
    return TickEngine(strategy=_make_strategy(), config=base, chat_id=0, user_id=0)


def test_create_client_routes_claude_managed(monkeypatch):
    _install_fake_handlers(monkeypatch)
    engine = _make_engine({"agent_key": "claude-managed", "model": "claude-fable-5"})
    client = asyncio.run(engine._create_client())
    assert isinstance(client, ManagedAgentClient)
    assert client.model == "claude-fable-5"
    assert client.slug == "managed_routing_test_agent_nonexistent"
    # Experiments must not reuse the persistent hosted session
    assert client.persist_session is False
    # Strategy instructions live in the managed agent's system prompt
    assert "Avoid chop." in client.system_prompt


def test_create_client_loop_mode_persists_session(monkeypatch):
    _install_fake_handlers(monkeypatch)
    engine = _make_engine({"agent_key": "claude-managed", "execution_mode": "loop"})
    client = asyncio.run(engine._create_client())
    assert isinstance(client, ManagedAgentClient)
    assert client.persist_session is True


def test_create_client_inline_model_key(monkeypatch):
    _install_fake_handlers(monkeypatch)
    engine = _make_engine({"agent_key": "claude-managed:claude-fable-5"})
    client = asyncio.run(engine._create_client())
    assert client.model == "claude-fable-5"


def test_managed_system_prompt_contents():
    strategy = _make_strategy()
    config = {"execution_mode": "dry_run"}
    system = build_managed_system_prompt(strategy, config, routines_section="[AVAILABLE ROUTINES]\n- x")
    assert "DRY RUN" in system
    assert "Trade BTC perps. Avoid chop." in system
    assert "/mnt/memory" in system
    assert "[AVAILABLE ROUTINES]" in system
    # No ACP ToolSearch preload in the managed path
    assert "ToolSearch" not in system


def test_managed_system_prompt_live_mode():
    strategy = _make_strategy()
    system = build_managed_system_prompt(strategy, {"execution_mode": "loop"}, "")
    assert "DRY RUN" not in system
    assert "manage_executors" in system


def test_managed_tick_prompt_is_lean():
    """Per-tick message excludes static content that lives in the system prompt."""
    prompt = build_managed_tick_prompt(
        config={"execution_mode": "loop", "total_amount_quote": 1000},
        core_data={"executors": "No active executors."},
        learnings="- chop kills",
        risk_state={"total_exposure": 0, "executor_count": 0, "is_blocked": False},
        tick_number=3,
        agent_id="fable_3",
    )
    assert "tick #3" in prompt
    assert "fable_3" in prompt
    assert "No active executors." in prompt
    assert "chop kills" in prompt
    assert "[RISK STATE]" in prompt
    # Strategy instructions are NOT repeated per tick
    assert "Avoid chop." not in prompt
