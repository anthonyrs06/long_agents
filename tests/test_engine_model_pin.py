"""Tests for pinning the ACP model via config (ANTHROPIC_MODEL passthrough)."""

from __future__ import annotations

import asyncio
import sys
import types

from condor.acp.client import ACPClient
from condor.trading_agent.config import AgentConfig
from condor.trading_agent.engine import TickEngine
from condor.trading_agent.strategy import Strategy


def _install_fake_handlers(monkeypatch):
    """Stub out handlers.agents._shared so _create_client needs no Telegram stack."""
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


def _make_engine(config: dict) -> TickEngine:
    strategy = Strategy(
        id="test12345678",
        name="Model Pin Test Agent Nonexistent",
        description="test",
        agent_key="claude-code",
        instructions="test",
    )
    base = {"execution_mode": "dry_run", "risk_limits": {}}
    base.update(config)
    return TickEngine(strategy=strategy, config=base, chat_id=0, user_id=0)


def test_agent_config_accepts_model_field():
    cfg = AgentConfig.from_dict({"model": "claude-fable-5"})
    assert cfg.model == "claude-fable-5"


def test_agent_config_model_defaults_empty():
    assert AgentConfig().model == ""


def test_acp_client_receives_anthropic_model_env(monkeypatch):
    _install_fake_handlers(monkeypatch)
    engine = _make_engine({"model": "claude-fable-5"})
    client = asyncio.run(engine._create_client())
    assert isinstance(client, ACPClient)
    assert client.extra_env == {"ANTHROPIC_MODEL": "claude-fable-5"}


def test_acp_client_no_env_when_model_unset(monkeypatch):
    _install_fake_handlers(monkeypatch)
    engine = _make_engine({})
    client = asyncio.run(engine._create_client())
    assert isinstance(client, ACPClient)
    assert client.extra_env is None
