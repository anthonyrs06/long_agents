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


def test_agent_config_accepts_core_routines():
    from condor.trading_agent.config import AgentConfig

    cfg = AgentConfig.from_dict({
        "core_routines": [
            "regime_radar",
            {"name": "position_health", "when": "position_open"},
        ]
    })
    assert cfg.core_routines[0] == "regime_radar"
    assert cfg.core_routines[1]["when"] == "position_open"
    assert AgentConfig.from_dict({}).core_routines == []


def test_engine_collects_core_routine_data(monkeypatch):
    _install_fake_handlers(monkeypatch)
    engine = _make_engine({
        "agent_key": "claude-managed",
        "core_routines": ["regime_radar", {"name": "position_health", "when": "position_open"}],
    })

    captured = {}

    async def fake_run(entries, agent_dir, chat_id, *, position_open=False, **kw):
        captured.update(
            entries=entries, agent_dir=agent_dir, chat_id=chat_id, position_open=position_open
        )
        return {"regime_radar": "REGIME: CHOP (confidence 0.10)"}

    import condor.trading_agent.engine as engine_mod
    monkeypatch.setattr(engine_mod, "run_core_routines", fake_run)

    out = asyncio.run(engine._collect_core_routine_data(position_open=True))
    assert out == {"regime_radar": "REGIME: CHOP (confidence 0.10)"}
    assert captured["entries"][0] == "regime_radar"
    assert captured["position_open"] is True
    assert captured["chat_id"] == 0
    assert str(captured["agent_dir"]).endswith("managed_routing_test_agent_nonexistent")


def test_engine_no_core_routines_returns_empty(monkeypatch):
    _install_fake_handlers(monkeypatch)
    engine = _make_engine({"agent_key": "claude-managed"})
    out = asyncio.run(engine._collect_core_routine_data(position_open=False))
    assert out == {}


def test_managed_tick_prompt_includes_routine_core_data():
    prompt = build_managed_tick_prompt(
        config={"execution_mode": "loop"},
        core_data={
            "executors": "No active executors.",
            "regime_radar": "REGIME: TRENDING_UP (confidence 0.62)",
            "market_snapshot": "last_close: 62000.00",
        },
        learnings="",
        risk_state={"total_exposure": 0, "executor_count": 0, "is_blocked": False},
    )
    assert "[CORE DATA - regime_radar]" in prompt
    assert "REGIME: TRENDING_UP" in prompt
    assert "[CORE DATA - market_snapshot]" in prompt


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
