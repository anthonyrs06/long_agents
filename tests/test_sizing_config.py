"""Tests for configurable margin/leverage sizing.

margin_quote + leverage are the single source of truth for trade sizing:
- [SIZING] section in tick prompts (derived notional + formulas)
- risk_limits.max_position_size_quote defaults to margin x leverage
- core routines receive notional_quote / leverage as shared config defaults
"""

from __future__ import annotations

import asyncio
import sys
import types

from condor.trading_agent.config import AgentConfig
from condor.trading_agent.engine import TickEngine
from condor.trading_agent.prompts import build_managed_tick_prompt, build_tick_prompt
from condor.trading_agent.strategy import Strategy


def _make_engine(config: dict) -> TickEngine:
    strategy = Strategy(
        id="test12345678",
        name="Sizing Test Agent Nonexistent",
        description="test",
        agent_key="claude-managed",
        instructions="Trade BTC perps.",
    )
    base = {"execution_mode": "dry_run"}
    base.update(config)
    return TickEngine(strategy=strategy, config=base, chat_id=0, user_id=0)


# ── AgentConfig fields ──


def test_agent_config_has_margin_and_leverage_fields():
    cfg = AgentConfig()
    assert cfg.margin_quote == 0.0  # 0 = sizing section disabled
    assert cfg.leverage == 1

    cfg = AgentConfig.from_dict({"margin_quote": 1000, "leverage": 30})
    assert cfg.margin_quote == 1000.0
    assert cfg.leverage == 30


# ── [SIZING] prompt section ──


def _managed_prompt(config: dict) -> str:
    return build_managed_tick_prompt(
        config=config,
        core_data={},
        learnings="",
        risk_state={"total_exposure": 0, "executor_count": 0, "drawdown_pct": 0},
    )


def test_managed_tick_prompt_includes_sizing_section():
    prompt = _managed_prompt(
        {"execution_mode": "loop", "margin_quote": 1000, "leverage": 30}
    )
    assert "[SIZING]" in prompt
    assert "$1,000.00" in prompt
    assert "30x" in prompt
    assert "$30,000.00" in prompt  # derived notional
    assert "leverage=30" in prompt  # executor instruction


def test_managed_tick_prompt_omits_sizing_when_margin_unset():
    prompt = _managed_prompt({"execution_mode": "loop"})
    assert "[SIZING]" not in prompt


def test_regular_tick_prompt_includes_sizing_section():
    strategy = Strategy(
        id="test12345678",
        name="Sizing Test Agent Nonexistent",
        description="test",
        agent_key="claude-code",
        instructions="Trade.",
    )
    prompt = build_tick_prompt(
        strategy=strategy,
        config={"execution_mode": "loop", "margin_quote": 500, "leverage": 10},
        core_data={},
        learnings="",
        summary="",
        recent_decisions="",
        risk_state={"total_exposure": 0, "executor_count": 0, "drawdown_pct": 0},
        cached_routines_section="",
    )
    assert "[SIZING]" in prompt
    assert "$5,000.00" in prompt  # 500 x 10


# ── Risk limit derivation ──


def test_engine_derives_max_position_from_margin_and_leverage():
    engine = _make_engine(
        {"margin_quote": 1000, "leverage": 30, "risk_limits": {"max_open_executors": 1}}
    )
    assert engine.risk.limits.max_position_size_quote == 30000.0
    assert engine.risk.limits.max_open_executors == 1


def test_explicit_risk_limit_wins_over_derivation():
    engine = _make_engine(
        {
            "margin_quote": 1000,
            "leverage": 30,
            "risk_limits": {"max_position_size_quote": 12345},
        }
    )
    assert engine.risk.limits.max_position_size_quote == 12345.0


def test_engine_derives_drawdown_reference_from_margin():
    engine = _make_engine(
        {"margin_quote": 1, "leverage": 30, "risk_limits": {"max_drawdown_pct": 20}}
    )
    assert engine.risk.limits.drawdown_reference_quote == 1.0


def test_explicit_drawdown_reference_wins_over_margin():
    engine = _make_engine(
        {
            "margin_quote": 1,
            "risk_limits": {"max_drawdown_pct": 20, "drawdown_reference_quote": 0},
        }
    )
    assert engine.risk.limits.drawdown_reference_quote == 0.0


def test_no_derivation_without_margin():
    engine = _make_engine({"risk_limits": {}})
    assert engine.risk.limits.max_position_size_quote == 500.0  # RiskLimits default


# ── Shared config for core routines ──

ROUTINE_SIZED = '''
from pydantic import BaseModel

class Config(BaseModel):
    """Echoes sizing config."""
    notional_quote: float = 0.0
    leverage: int = 1

async def run(config, context):
    return f"notional={config.notional_quote:.0f} lev={config.leverage}"
'''

ROUTINE_PLAIN = '''
from pydantic import BaseModel

class Config(BaseModel):
    """No sizing fields -- extra shared keys must be ignored."""
    label: str = "x"

async def run(config, context):
    return f"plain {config.label}"
'''


def _write_routine(agent_dir, name: str, source: str) -> None:
    routines_dir = agent_dir / "routines"
    routines_dir.mkdir(parents=True, exist_ok=True)
    (routines_dir / f"{name}.py").write_text(source)


def test_shared_config_injected_into_core_routines(tmp_path):
    from condor.trading_agent.core_routines import run_core_routines

    _write_routine(tmp_path, "sized", ROUTINE_SIZED)
    out = asyncio.run(
        run_core_routines(
            ["sized"],
            tmp_path,
            chat_id=0,
            shared_config={"notional_quote": 30000.0, "leverage": 30},
        )
    )
    assert out["sized"] == "notional=30000 lev=30"


def test_entry_config_wins_over_shared_config(tmp_path):
    from condor.trading_agent.core_routines import run_core_routines

    _write_routine(tmp_path, "sized", ROUTINE_SIZED)
    out = asyncio.run(
        run_core_routines(
            [{"name": "sized", "config": {"notional_quote": 999.0}}],
            tmp_path,
            chat_id=0,
            shared_config={"notional_quote": 30000.0, "leverage": 30},
        )
    )
    assert out["sized"] == "notional=999 lev=30"


def test_shared_config_ignored_by_routines_without_fields(tmp_path):
    from condor.trading_agent.core_routines import run_core_routines

    _write_routine(tmp_path, "plain", ROUTINE_PLAIN)
    out = asyncio.run(
        run_core_routines(
            ["plain"],
            tmp_path,
            chat_id=0,
            shared_config={"notional_quote": 30000.0, "leverage": 30},
        )
    )
    assert out["plain"] == "plain x"
