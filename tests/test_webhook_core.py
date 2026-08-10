"""TDD: TradingView webhook core — parse, barriers, opposite policy, dry-run."""

from __future__ import annotations

import pytest

from condor.webhook.executor_config import build_position_executor_config
from condor.webhook.models import (
    OppositeSignalPolicy,
    TrailingStop,
    WebhookStrategy,
    strategy_from_dict,
    validate_strategy,
)
from condor.webhook.opposite import OppositeDecision, decide_opposite_signal
from condor.webhook.parse import ParseError, parse_tradingview_alert


def test_parse_buy_alert():
    alert = parse_tradingview_alert(
        {"action": "buy", "symbol": "BTCUSD", "price": 65000, "alert_id": "t1"}
    )
    assert alert.side == 1
    assert alert.symbol == "BTCUSD"
    assert alert.alert_id == "t1"
    assert alert.tv_price == 65000.0


def test_parse_sell_and_short_aliases():
    assert parse_tradingview_alert({"action": "sell"}).side == 2
    assert parse_tradingview_alert({"action": "short"}).side == 2
    assert parse_tradingview_alert({"action": "long"}).side == 1


def test_parse_rejects_unknown_action():
    with pytest.raises(ParseError):
        parse_tradingview_alert({"action": "hold"})


def test_validate_strategy_requires_trailing():
    s = WebhookStrategy(
        strategy_id="tv_btc",
        name="BTC",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=10,
        margin_quote=10,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(activation_price=0.0, trailing_delta=0.005),
    )
    with pytest.raises(ValueError, match="trailing"):
        validate_strategy(s)


def test_build_executor_config_sizes_from_margin_times_leverage():
    """$1 margin at 30x → $30 notional → amount = 30 / mid."""
    strategy = WebhookStrategy(
        strategy_id="tv_btc",
        name="BTC",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=30,
        margin_quote=1.0,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(activation_price=0.015, trailing_delta=0.005),
        controller_id="tv_webhook_btc",
    )
    assert strategy.notional_quote == pytest.approx(30.0)
    cfg = build_position_executor_config(strategy, side=1, mid_price=50000.0)
    assert cfg["type"] == "position_executor"
    assert cfg["side"] == 1
    assert cfg["amount"] == pytest.approx(0.0006, rel=1e-6)
    assert cfg["leverage"] == 30
    tbc = cfg["triple_barrier_config"]
    assert tbc["take_profit"] == 0.02
    assert tbc["stop_loss"] == 0.01
    assert tbc["trailing_stop"] == {
        "activation_price": 0.015,
        "trailing_delta": 0.005,
    }
    assert cfg["controller_id"] == "tv_webhook_btc"


def test_strategy_from_dict_accepts_margin_quote():
    s = strategy_from_dict(
        {
            "strategy_id": "tv_m",
            "name": "M",
            "server": "local",
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "leverage": 30,
            "margin_quote": 1.0,
            "take_profit": 0.02,
            "stop_loss": 0.01,
            "trailing_stop": {"activation_price": 0.015, "trailing_delta": 0.005},
        }
    )
    assert s.margin_quote == 1.0
    assert s.notional_quote == pytest.approx(30.0)


def test_strategy_from_dict_legacy_notional_converts_to_margin():
    """Legacy YAML notional_quote was position size; preserve size via margin = notional/lev."""
    s = strategy_from_dict(
        {
            "strategy_id": "tv_legacy",
            "name": "L",
            "server": "local",
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "leverage": 10,
            "notional_quote": 100,
            "take_profit": 0.02,
            "stop_loss": 0.01,
            "trailing_stop": {"activation_price": 0.015, "trailing_delta": 0.005},
        }
    )
    assert s.margin_quote == pytest.approx(10.0)
    assert s.notional_quote == pytest.approx(100.0)
    cfg = build_position_executor_config(s, side=1, mid_price=50000.0)
    assert cfg["amount"] == pytest.approx(0.002, rel=1e-6)


def test_public_dict_exposes_margin_and_derived_notional():
    s = WebhookStrategy(
        strategy_id="tv_p",
        name="P",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=30,
        margin_quote=1.0,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(0.015, 0.005),
    )
    pub = s.to_public_dict()
    assert pub["margin_quote"] == 1.0
    assert pub["notional_quote"] == pytest.approx(30.0)
    assert "notional_quote" in s.to_storage_dict() or "margin_quote" in s.to_storage_dict()
    stored = s.to_storage_dict()
    assert stored["margin_quote"] == 1.0
    # Derived notional kept for older Condor processes / ledger readers.
    assert stored.get("notional_quote") == pytest.approx(30.0)


def test_opposite_same_side_is_noop():
    d = decide_opposite_signal(
        incoming_side=1,
        open_sides=[1],
        policy=OppositeSignalPolicy.CLOSE_AND_FLIP,
        max_open_positions=1,
    )
    assert d == OppositeDecision.NOOP_SAME_SIDE


def test_opposite_block_policy():
    d = decide_opposite_signal(
        incoming_side=2,
        open_sides=[1],
        policy=OppositeSignalPolicy.BLOCK,
        max_open_positions=1,
    )
    assert d == OppositeDecision.BLOCK


def test_opposite_ignore_policy():
    d = decide_opposite_signal(
        incoming_side=2,
        open_sides=[1],
        policy=OppositeSignalPolicy.IGNORE,
        max_open_positions=1,
    )
    assert d == OppositeDecision.IGNORE


def test_opposite_close_and_flip():
    d = decide_opposite_signal(
        incoming_side=2,
        open_sides=[1],
        policy=OppositeSignalPolicy.CLOSE_AND_FLIP,
        max_open_positions=1,
    )
    assert d == OppositeDecision.CLOSE_AND_FLIP


def test_opposite_flat_allows_enter():
    d = decide_opposite_signal(
        incoming_side=1,
        open_sides=[],
        policy=OppositeSignalPolicy.CLOSE_AND_FLIP,
        max_open_positions=1,
    )
    assert d == OppositeDecision.ENTER


def test_dry_run_entry_does_not_create_executor(tmp_path):
    import asyncio

    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_btc",
        name="BTC",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=10,
        margin_quote=10,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(activation_price=0.015, trailing_delta=0.005),
        dry_run=True,
        controller_id="tv_webhook_btc",
    )
    created = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "should-not-happen"}

    async def fake_mid(*_a, **_k):
        return 50000.0

    async def fake_open(*_a, **_k):
        return []

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=None,
        get_mid_price=fake_mid,
        list_open_executors=fake_open,
        capture_context=lambda *_a, **_k: {"mid": 50000.0},
    )
    result = asyncio.run(
        svc.handle_alert(
            strategy,
            {"action": "buy", "symbol": "BTCUSD", "alert_id": "a1", "price": 50000},
        )
    )
    assert result["status"] == "dry_run"
    assert created == []
    assert (tmp_path / "tv_btc" / "trades.jsonl").exists()


def test_create_executor_runs_before_context_capture(tmp_path):
    """Hot path must not await HA/TT context before create_executor."""
    import asyncio

    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_btc",
        name="BTC",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=10,
        margin_quote=10,
        take_profit=0.02,
        stop_loss=0.01,
        trailing_stop=TrailingStop(activation_price=0.015, trailing_delta=0.005),
        dry_run=False,
        controller_id="tv_webhook_btc",
        cooldown_sec=0,
    )
    order: list[str] = []
    gate = asyncio.Event()

    async def slow_context(*_a, **_k):
        order.append("context_start")
        await gate.wait()
        order.append("context_done")
        return {"mid": 50000.0}

    async def fake_create(*_a, **_k):
        order.append("create")
        return {"executor_id": "ex-1"}

    async def fake_open(*_a, **_k):
        return []

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        get_mid_price=None,
        list_open_executors=fake_open,
        capture_context=slow_context,
    )

    async def run():
        result = await svc.handle_alert(
            strategy,
            {"action": "buy", "symbol": "BTCUSD", "alert_id": "fast-1", "price": 50000},
        )
        assert result["status"] == "entered"
        assert "create" in order
        # Create must complete before context work; context may not have started yet.
        if "context_start" in order:
            assert order.index("create") < order.index("context_start")
        gate.set()
        await asyncio.sleep(0.05)
        return result

    asyncio.run(run())
    assert order[0] == "create"
