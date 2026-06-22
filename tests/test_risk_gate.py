"""Regression tests for the risk-gate permission callback.

Bug history: the brain's first two valid LONG signals (session 2, ticks 64/66)
were blocked with "missing controller_id" because the gate only looked for
controller_id INSIDE executor_config, while the prompt instructs agents to
pass it as a TOP-LEVEL manage_executors arg.
"""

from __future__ import annotations

import asyncio
import sys
import types

from condor.trading_agent.risk import (
    RiskEngine,
    RiskLimits,
    RiskState,
    auto_approve_with_risk_check,
    deny_tool,
    format_block_result,
)


def _install_fake_handlers(monkeypatch):
    shared = types.ModuleType("handlers.agents._shared")
    shared.is_dangerous_tool_call = lambda tc: "manage_executors" in (
        tc.get("tool", "") or tc.get("title", "")
    )
    handlers_pkg = types.ModuleType("handlers")
    agents_pkg = types.ModuleType("handlers.agents")
    handlers_pkg.agents = agents_pkg
    agents_pkg._shared = shared
    monkeypatch.setitem(sys.modules, "handlers", handlers_pkg)
    monkeypatch.setitem(sys.modules, "handlers.agents", agents_pkg)
    monkeypatch.setitem(sys.modules, "handlers.agents._shared", shared)


OPTIONS = [
    {"optionId": "allow", "kind": "allow_once"},
    {"optionId": "deny", "kind": "deny"},
]


def _callback(execution_mode: str = "loop", max_position: float = 30000.0, min_sl_fraction: float = 0.0):
    engine = RiskEngine(RiskLimits(max_position_size_quote=max_position, max_open_executors=1))
    return auto_approve_with_risk_check(
        engine, RiskState(), execution_mode=execution_mode, min_sl_fraction=min_sl_fraction
    )


def _create_call(top_level_controller: bool, config_controller: bool = False) -> dict:
    input_data: dict = {
        "action": "create",
        "executor_type": "position_executor",
        "executor_config": {
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "side": 1,
            "amount": 0.47,
            "leverage": 30,
        },
    }
    if top_level_controller:
        input_data["controller_id"] = "fable_btc_perp_brain_2"
    if config_controller:
        input_data["executor_config"]["controller_id"] = "fable_btc_perp_brain_2"
    return {"tool": "mcp__condor__manage_executors", "input": input_data}


def _run(callback, tool_call) -> dict:
    return asyncio.run(callback(tool_call, OPTIONS))


def test_top_level_controller_id_is_allowed(monkeypatch):
    """The exact shape the prompt instructs: controller_id as a TOP-LEVEL arg."""
    _install_fake_handlers(monkeypatch)
    result = _run(_callback(), _create_call(top_level_controller=True))
    assert result["outcome"] == {"outcome": "selected", "optionId": "allow"}


def test_executor_config_controller_id_still_allowed(monkeypatch):
    _install_fake_handlers(monkeypatch)
    result = _run(_callback(), _create_call(top_level_controller=False, config_controller=True))
    assert result["outcome"] == {"outcome": "selected", "optionId": "allow"}


def test_missing_controller_id_still_blocked(monkeypatch):
    _install_fake_handlers(monkeypatch)
    result = _run(_callback(), _create_call(top_level_controller=False))
    assert result["outcome"] == {"outcome": "cancelled"}
    assert result["block_reason"] == "missing controller_id on manage_executors create"


def test_position_limit_still_blocks(monkeypatch):
    _install_fake_handlers(monkeypatch)
    call = _create_call(top_level_controller=True)
    call["input"]["executor_config"]["total_amount_quote"] = 50000
    result = _run(_callback(max_position=30000), call)
    assert result["outcome"] == {"outcome": "cancelled"}
    assert "position limit" in result["block_reason"]


def test_dry_run_blocks_create_even_with_controller_id(monkeypatch):
    _install_fake_handlers(monkeypatch)
    result = _run(_callback(execution_mode="dry_run"), _create_call(top_level_controller=True))
    assert result["outcome"] == {"outcome": "cancelled"}
    assert "dry_run" in result["block_reason"]


def test_stop_loss_below_floor_blocked(monkeypatch):
    _install_fake_handlers(monkeypatch)
    call = _create_call(top_level_controller=True)
    call["input"]["executor_config"]["triple_barrier_config"] = {
        "stop_loss": 0.001,
        "take_profit": 0.003333,
    }
    result = _run(_callback(min_sl_fraction=0.003333), call)
    assert result["outcome"] == {"outcome": "cancelled"}
    assert "stop_loss" in result["block_reason"]
    assert "ATR noise floor" in result["block_reason"]


def test_format_block_result_includes_reason():
    text = format_block_result("execution_mode=dry_run blocks manage_executors(create)")
    assert "dry_run" in text
    assert "Do not retry" in text


def test_deny_tool_shape():
    result = deny_tool("test reason")
    assert result["block_reason"] == "test reason"
