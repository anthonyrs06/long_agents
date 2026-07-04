"""Armed-entry bug fixes discovered live by fable_ha_cursor_brain session 4.

1. created_tick=0: the MCP tool runs in a stdio subprocess where the engine
   registry is empty — it must stamp the arming tick from the ON-DISK journal.
2. Fire path 400: build_executor_config omitted the executor 'type' field.
3. HA agents: flip confirmation must run on the agent's candle basis — a raw
   flip that HA smoothing never confirms must not fire an HA agent's entry.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from condor.trading_agent.armed_entry import (
    ArmedEntry,
    build_executor_config,
    load_armed_entry,
    run_armed_entry_cycle,
    save_armed_entry,
)


# ── 1. Journal-based tick stamping (cross-process) ──


def test_arm_stamps_tick_from_on_disk_journal(tmp_path, monkeypatch):
    import condor.trading_agent.journal as journal_mod
    from condor.trading_agent.journal import JournalManager
    from mcp_servers.condor.server import _local_manage_armed_entry

    # Simulate a live session on disk: agent dir + session with 7 ticks
    agent_dir = tmp_path / "fable_ha_cursor_brain"
    session_dir = agent_dir / "sessions" / "session_9"
    session_dir.mkdir(parents=True)
    jm = JournalManager("fable_ha_cursor_brain_9", session_dir=session_dir, agent_dir=agent_dir)
    for i in range(7):
        jm.record_tick(f"tick {i + 1}")
    jm.close()

    monkeypatch.setattr(journal_mod, "_agents_root", lambda: tmp_path, raising=False)

    def fake_resolve(agent_id):
        return session_dir, agent_dir

    monkeypatch.setattr(journal_mod, "resolve_agent_dirs", fake_resolve)
    import mcp_servers.condor.server as server_mod
    # Ensure no engine is registered (subprocess reality)
    from condor.trading_agent import engine as engine_mod
    monkeypatch.setattr(engine_mod, "_engines", {})

    result = _local_manage_armed_entry({
        "agent_id": "fable_ha_cursor_brain_9",
        "action": "arm",
        "direction": "long",
        "sl_fraction": 0.006667,
        "ttl_ticks": 3,
    })
    assert "error" not in result, result
    assert result["armed"]["created_tick"] == 7

    persisted = load_armed_entry(agent_dir)
    assert persisted.created_tick == 7


# ── 2. Fire config includes executor type ──


def test_build_executor_config_includes_type():
    entry = ArmedEntry(direction="long", sl_fraction=0.006667)
    cfg = build_executor_config(
        entry, price=60000.0, connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD", leverage=30, notional_quote=30.0,
    )
    assert cfg["type"] == "position_executor"
    assert cfg["side"] == 1
    assert cfg["triple_barrier_config"]["take_profit"] == 0.003333


# ── 3. HA-aware flip confirmation ──


def _flip_candles(drop: float, interval_sec=900):
    """420 bars at 100, 29 at 110 (±2 wicks), then one red bar closing at ``drop``.

    Empirically calibrated against target_trend + heikin_ashi: a drop to ~102
    crosses the RAW band but the HA close ((o+h+l+c)/4 anchored at 110) does
    not; a drop to ~90 flips both bases.
    """
    total = 450
    start = time.time() - (total + 5) * interval_sec
    out = []
    for i, p in enumerate([100.0] * 420 + [110.0] * 29):
        out.append({
            "timestamp": start + i * interval_sec,
            "open": p, "high": p + 2, "low": p - 2, "close": p, "volume": 1.0,
        })
    out.append({
        "timestamp": start + 449 * interval_sec,
        "open": 110.0, "high": 110.0, "low": drop - 2, "close": drop, "volume": 1.0,
    })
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


def _cycle(tmp_path, client, candle_type="standard"):
    return asyncio.run(run_armed_entry_cycle(
        agent_dir=tmp_path,
        client=client,
        execution_mode="loop",
        position_open=False,
        current_tick=1,
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=30,
        notional_quote=30.0,
        account_name="master_account",
        controller_id="test_agent_1",
        executor_count=0,
        max_open_executors=1,
        candle_type=candle_type,
    ))


def test_raw_flip_fires_standard_entry(tmp_path):
    save_armed_entry(tmp_path, ArmedEntry(direction="short", sl_fraction=0.005, created_tick=1))
    client = _FakeClient(_flip_candles(drop=90.0))
    out = _cycle(tmp_path, client, candle_type="standard")
    assert "FIRED" in out
    assert client.executors.created[0]["type"] == "position_executor"


def test_ha_agent_does_not_fire_on_raw_only_flip(tmp_path):
    """A drop that flips raw TT but not HA TT must hold an HA agent's intent."""
    candles = _flip_candles(drop=102.0)
    # sanity: raw fires, HA does not
    save_armed_entry(tmp_path, ArmedEntry(direction="short", sl_fraction=0.005, created_tick=1))
    raw_out = _cycle(tmp_path, _FakeClient(candles), candle_type="standard")
    assert "FIRED" in raw_out

    save_armed_entry(tmp_path, ArmedEntry(direction="short", sl_fraction=0.005, created_tick=1))
    ha_out = _cycle(tmp_path, _FakeClient(candles), candle_type="heikin_ashi")
    assert "FIRED" not in ha_out


def test_ha_flip_fires_ha_entry(tmp_path):
    """A hard drop flips both bases — HA agent fires too."""
    save_armed_entry(tmp_path, ArmedEntry(direction="short", sl_fraction=0.005, created_tick=1))
    out = _cycle(tmp_path, _FakeClient(_flip_candles(drop=90.0)), candle_type="heikin_ashi")
    assert "FIRED" in out
