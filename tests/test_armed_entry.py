"""Tests for the deterministic armed-entry module.

Covers the pure decision/config functions (evaluate_armed_entry,
build_executor_config), state persistence round-trips, and the
run_armed_entry_cycle orchestration which fires on a confirmed Target Trend
flip while honouring execution_mode (simulate in dry_run, create in loop).
"""

from __future__ import annotations

import asyncio
import time

from condor.trading_agent.armed_entry import (
    DEFAULT_TTL_TICKS,
    ArmedDecision,
    ArmedEntry,
    build_executor_config,
    clear_armed_entry,
    evaluate_armed_entry,
    load_armed_entry,
    run_armed_entry_cycle,
    save_armed_entry,
)

WARMUP = 400


# ---------------------------------------------------------------------------
# Pure decision logic
# ---------------------------------------------------------------------------


def _entry(direction="short", **kw):
    return ArmedEntry(direction=direction, sl_fraction=kw.pop("sl_fraction", 0.005), **kw)


def test_fire_on_matching_long_signal():
    d, _ = evaluate_armed_entry(
        _entry("long"), signal_up=True, signal_dn=False, position_open=False, current_tick=1
    )
    assert d is ArmedDecision.FIRE


def test_fire_on_matching_short_signal():
    d, _ = evaluate_armed_entry(
        _entry("short"), signal_up=False, signal_dn=True, position_open=False, current_tick=1
    )
    assert d is ArmedDecision.FIRE


def test_cancel_on_opposite_signal():
    d, reason = evaluate_armed_entry(
        _entry("long"), signal_up=False, signal_dn=True, position_open=False, current_tick=1
    )
    assert d is ArmedDecision.CANCEL
    assert "opposite" in reason


def test_cancel_when_position_open():
    d, reason = evaluate_armed_entry(
        _entry("short"), signal_up=False, signal_dn=True, position_open=True, current_tick=1
    )
    assert d is ArmedDecision.CANCEL
    assert "position" in reason


def test_expire_on_ttl():
    e = _entry("short", created_tick=0, ttl_ticks=5)
    d, _ = evaluate_armed_entry(
        e, signal_up=False, signal_dn=False, position_open=False, current_tick=5
    )
    assert d is ArmedDecision.EXPIRE


def test_hold_before_ttl_without_signal():
    e = _entry("short", created_tick=0, ttl_ticks=5)
    d, _ = evaluate_armed_entry(
        e, signal_up=False, signal_dn=False, position_open=False, current_tick=2
    )
    assert d is ArmedDecision.HOLD


def test_default_ttl():
    assert _entry().ttl_ticks == DEFAULT_TTL_TICKS


# ---------------------------------------------------------------------------
# build_executor_config
# ---------------------------------------------------------------------------


def test_build_executor_config_short():
    cfg = build_executor_config(
        _entry("short", sl_fraction=0.005),
        price=80.0,
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=30,
        notional_quote=30000.0,
    )
    assert cfg["side"] == 2
    assert cfg["amount"] == round(30000.0 / 80.0, 6)
    assert cfg["leverage"] == 30
    assert cfg["triple_barrier_config"]["take_profit"] == round(0.10 / 30, 6)
    assert cfg["triple_barrier_config"]["stop_loss"] == 0.005
    assert cfg["triple_barrier_config"]["open_order_type"] == 1


def test_build_executor_config_long_side():
    cfg = build_executor_config(
        _entry("long"), price=100.0, connector_name="x", trading_pair="BTC-USD",
        leverage=20, notional_quote=20000.0,
    )
    assert cfg["side"] == 1


# ---------------------------------------------------------------------------
# State persistence
# ---------------------------------------------------------------------------


def test_state_roundtrip(tmp_path):
    assert load_armed_entry(tmp_path) is None
    e = _entry("short", note="thesis", created_tick=3)
    save_armed_entry(tmp_path, e)
    loaded = load_armed_entry(tmp_path)
    assert loaded is not None
    assert loaded.direction == "short"
    assert loaded.created_tick == 3
    assert clear_armed_entry(tmp_path) is True
    assert load_armed_entry(tmp_path) is None
    assert clear_armed_entry(tmp_path) is False


# ---------------------------------------------------------------------------
# run_armed_entry_cycle (orchestration with fakes)
# ---------------------------------------------------------------------------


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


def _bear_flip_candles():
    # Bull regime then a drop on the last confirmed bar -> signal_dn True.
    return _candles((420, 100.0), (29, 110.0), (1, 80.0))


def _flat_candles():
    return _candles((450, 100.0))


class _FakeExecutors:
    def __init__(self):
        self.created = []

    async def create_executor(self, executor_config, account_name, controller_id):
        self.created.append({
            "executor_config": executor_config,
            "account_name": account_name,
            "controller_id": controller_id,
        })
        return {"executor_id": "exec_123"}


class _FakeMarketData:
    def __init__(self, candles):
        self._candles = candles

    async def get_candles(self, connector_name, trading_pair, interval, max_records):
        return self._candles


class _FakeClient:
    def __init__(self, candles):
        self.market_data = _FakeMarketData(candles)
        self.executors = _FakeExecutors()


def _run(agent_dir, client, **kw):
    defaults = dict(
        agent_dir=agent_dir,
        client=client,
        execution_mode="loop",
        position_open=False,
        current_tick=1,
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=30,
        notional_quote=30000.0,
        account_name="master_account",
        controller_id="agent_x",
        executor_count=0,
        max_open_executors=1,
    )
    defaults.update(kw)
    return asyncio.run(run_armed_entry_cycle(**defaults))


def test_cycle_returns_none_when_nothing_armed(tmp_path):
    assert _run(tmp_path, _FakeClient(_flat_candles())) is None


def test_cycle_fires_executor_in_loop(tmp_path):
    save_armed_entry(tmp_path, _entry("short"))
    client = _FakeClient(_bear_flip_candles())
    out = _run(tmp_path, client)
    assert "FIRED" in out
    assert len(client.executors.created) == 1
    assert client.executors.created[0]["executor_config"]["side"] == 2
    assert load_armed_entry(tmp_path) is None  # cleared after fire


def test_cycle_simulates_in_dry_run(tmp_path):
    save_armed_entry(tmp_path, _entry("short"))
    client = _FakeClient(_bear_flip_candles())
    out = _run(tmp_path, client, execution_mode="dry_run")
    assert "simulated" in out.lower()
    assert len(client.executors.created) == 0
    assert load_armed_entry(tmp_path) is None


def test_cycle_holds_without_signal(tmp_path):
    save_armed_entry(tmp_path, _entry("short", created_tick=1, ttl_ticks=5))
    client = _FakeClient(_flat_candles())
    out = _run(tmp_path, client, current_tick=2)
    assert "pending" in out.lower()
    assert load_armed_entry(tmp_path) is not None  # retained


def test_cycle_cancels_when_position_open(tmp_path):
    save_armed_entry(tmp_path, _entry("short"))
    client = _FakeClient(_bear_flip_candles())
    out = _run(tmp_path, client, position_open=True)
    assert "cleared" in out.lower()
    assert len(client.executors.created) == 0
    assert load_armed_entry(tmp_path) is None


def test_cycle_blocks_fire_at_max_executors(tmp_path):
    save_armed_entry(tmp_path, _entry("short"))
    client = _FakeClient(_bear_flip_candles())
    out = _run(tmp_path, client, executor_count=1, max_open_executors=1)
    assert "max open executors" in out.lower()
    assert len(client.executors.created) == 0
    assert load_armed_entry(tmp_path) is None
