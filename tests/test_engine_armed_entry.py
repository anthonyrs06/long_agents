"""Wiring tests for TickEngine._run_armed_entry.

The cycle logic is covered in test_armed_entry.py; here we verify the engine
adapter passes config-derived sizing/risk/execution_mode through and skips the
work when nothing is armed.
"""

from __future__ import annotations

import asyncio
import time
import types

from condor.trading_agent.armed_entry import ArmedEntry, save_armed_entry
from condor.trading_agent.engine import TickEngine
from condor.trading_agent.risk import RiskEngine, RiskLimits


def _engine(tmp_path, config):
    eng = TickEngine.__new__(TickEngine)
    eng.strategy = types.SimpleNamespace(agent_dir=tmp_path, slug="opus", agent_key="claude-managed")
    eng.config = config
    eng.journal = None
    eng.agent_id = "opus_e1"
    eng.risk = RiskEngine(RiskLimits(max_open_executors=int(config.get("risk_limits", {}).get("max_open_executors", 1))))
    return eng


def _candles(*segments, interval_sec=900):
    total = sum(n for n, _ in segments)
    start = time.time() - (total + 5) * interval_sec
    out, i = [], 0
    for count, price in segments:
        for _ in range(count):
            out.append({
                "timestamp": start + i * interval_sec,
                "open": price, "high": price, "low": price, "close": price, "volume": 1.0,
            })
            i += 1
    return out


class _FakeExecutors:
    def __init__(self):
        self.created = []

    async def create_executor(self, executor_config, account_name, controller_id):
        self.created.append(executor_config)
        return {"executor_id": "exec_1"}


class _FakeMarketData:
    def __init__(self, candles):
        self._candles = candles

    async def get_candles(self, connector_name, trading_pair, interval, max_records):
        return self._candles


class _FakeClient:
    def __init__(self, candles):
        self.market_data = _FakeMarketData(candles)
        self.executors = _FakeExecutors()


def test_start_clears_stale_intent_from_previous_session(tmp_path, monkeypatch):
    """An intent armed in session N must not leak into session N+1."""
    import condor.trading_agent.strategy as strategy_mod
    from condor.trading_agent.armed_entry import load_armed_entry
    from condor.trading_agent.strategy import Strategy

    monkeypatch.setattr(strategy_mod, "_DATA_ROOT", tmp_path)
    strategy = Strategy(
        id="stale123456",
        name="Stale Intent Test Agent",
        description="t",
        agent_key="claude-managed",
        instructions="Trade.",
    )
    save_armed_entry(strategy.agent_dir, ArmedEntry(direction="long", sl_fraction=0.005, created_tick=170))

    engine = TickEngine(
        strategy=strategy,
        config={"agent_key": "claude-managed", "execution_mode": "loop", "risk_limits": {}},
        chat_id=0,
        user_id=0,
    )

    async def _run():
        await engine.start()
        await engine.stop()

    asyncio.run(_run())
    assert load_armed_entry(strategy.agent_dir) is None


def test_engine_stamps_candle_type_from_core_routines(tmp_path):
    """The engine derives the armed-entry candle basis from config, not the LLM."""
    eng = _engine(tmp_path, {
        "execution_mode": "dry_run", "margin_quote": 1000, "leverage": 30,
        "core_routines": [
            {"name": "market_snapshot", "config": {"candle_type": "heikin_ashi"}},
            {"name": "target_trend", "config": {"candle_type": "heikin_ashi"}},
        ],
    })
    assert eng._armed_entry_candle_type() == "heikin_ashi"

    eng_std = _engine(tmp_path, {
        "execution_mode": "dry_run",
        "core_routines": ["target_trend"],
    })
    assert eng_std._armed_entry_candle_type() == "standard"


def test_returns_none_when_nothing_armed(tmp_path):
    eng = _engine(tmp_path, {"execution_mode": "loop", "margin_quote": 1000, "leverage": 30})
    out = asyncio.run(eng._run_armed_entry(_FakeClient(_candles((450, 100.0))), position_open=False))
    assert out is None


def test_fires_in_loop_with_config_sizing(tmp_path):
    save_armed_entry(tmp_path, ArmedEntry(direction="short", sl_fraction=0.005))
    eng = _engine(tmp_path, {
        "execution_mode": "loop", "margin_quote": 1000, "leverage": 30,
        "risk_limits": {"max_open_executors": 1},
    })
    client = _FakeClient(_candles((420, 100.0), (29, 110.0), (1, 80.0)))
    out = asyncio.run(eng._run_armed_entry(client, position_open=False))
    assert "FIRED" in out
    assert len(client.executors.created) == 1
    cfg = client.executors.created[0]
    assert cfg["leverage"] == 30
    assert cfg["amount"] == round(30000.0 / 80.0, 6)  # notional = margin*leverage


def test_simulates_in_dry_run(tmp_path):
    save_armed_entry(tmp_path, ArmedEntry(direction="short", sl_fraction=0.005))
    eng = _engine(tmp_path, {"execution_mode": "dry_run", "margin_quote": 1000, "leverage": 30})
    client = _FakeClient(_candles((420, 100.0), (29, 110.0), (1, 80.0)))
    out = asyncio.run(eng._run_armed_entry(client, position_open=False))
    assert "simulated" in out.lower()
    assert len(client.executors.created) == 0
