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
    # UI stores margin-ROI fractions; HB gets price% = ui / leverage.
    assert tbc["take_profit"] == pytest.approx(0.02 / 30)
    assert tbc["stop_loss"] == pytest.approx(0.01 / 30)
    assert tbc["trailing_stop"]["activation_price"] == pytest.approx(0.015 / 30)
    assert tbc["trailing_stop"]["trailing_delta"] == pytest.approx(0.005 / 30)
    assert cfg["controller_id"] == "tv_webhook_btc"
    assert cfg["barrier_conversion"]["margin_roi"]["take_profit"] == 0.02
    assert cfg["barrier_conversion"]["hb_price_pct"]["take_profit"] == pytest.approx(0.02 / 30)
    assert cfg["barrier_conversion"]["leverage"] == 30


def test_build_executor_config_converts_margin_roi_barriers_by_leverage():
    """$1 / 20× / TP 20% of margin → HB take_profit 1% price."""
    strategy = WebhookStrategy(
        strategy_id="tv_roi",
        name="ROI",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
        controller_id="tv_webhook_roi",
    )
    cfg = build_position_executor_config(strategy, side=1, mid_price=50000.0)
    tbc = cfg["triple_barrier_config"]
    assert tbc["take_profit"] == pytest.approx(0.01)
    assert tbc["stop_loss"] == pytest.approx(0.02)
    assert tbc["trailing_stop"]["activation_price"] == pytest.approx(0.005)
    assert tbc["trailing_stop"]["trailing_delta"] == pytest.approx(0.00125)


def test_build_executor_config_rejects_leverage_below_one():
    strategy = WebhookStrategy(
        strategy_id="tv_bad_lev",
        name="Bad",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=0,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
    )
    with pytest.raises(ValueError, match="leverage"):
        build_position_executor_config(strategy, side=1, mid_price=50000.0)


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


def test_list_open_executors_failure_is_fail_closed(tmp_path):
    """Lookup failure must not treat the book as flat and ENTER again."""
    import asyncio
    import json

    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_fail_closed",
        name="FC",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
        dry_run=False,
        controller_id="tv_webhook_fc",
        max_open_positions=1,
    )
    created: list[object] = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "should-not-happen"}

    async def boom(*_a, **_k):
        raise RuntimeError("hb down")

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        list_open_executors=boom,
        get_mid_price=None,
    )
    result = asyncio.run(
        svc.handle_alert(
            strategy,
            {"action": "buy", "symbol": "BTCUSD", "alert_id": "fc-1", "price": 50000},
        )
    )
    assert result["status"] == "error"
    assert result.get("retryable") is True
    assert "list_open" in str(result.get("error", "")).lower() or "open" in str(
        result.get("error", "")
    ).lower()
    assert created == []
    ledger = (tmp_path / "tv_fail_closed" / "trades.jsonl").read_text()
    events = [json.loads(line) for line in ledger.strip().splitlines() if line.strip()]
    assert any(e.get("event") == "entry_error" for e in events)
    assert not any(e.get("event") == "entry" for e in events)


@pytest.mark.parametrize(
    "side_raw,expected",
    [
        ("BUY", 1),
        ("SELL", 2),
        ("buy", 1),
        ("sell", 2),
        (1, 1),
        (2, 2),
        ("1", 1),
        ("2", 2),
        ("LONG", 1),
        ("SHORT", 2),
    ],
)
def test_parse_executor_side_labels(side_raw, expected):
    from condor.webhook.sides import parse_executor_side

    assert parse_executor_side(side_raw) == expected


def test_legacy_buy_string_side_triggers_close_and_flip(tmp_path):
    """Live HB returns BUY/SELL; opposite alert must flip, not silent ENTER."""
    import asyncio
    import json

    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_side_parse",
        name="SP",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
        dry_run=False,
        controller_id="tv_webhook_sp",
        max_open_positions=1,
        cooldown_sec=0,
        on_opposite_signal=OppositeSignalPolicy.CLOSE_AND_FLIP,
    )
    created: list[dict] = []
    stopped: list[str] = []

    async def fake_create(*_a, **kwargs):
        created.append(kwargs.get("config") or {})
        return {"executor_id": "new-short"}

    async def fake_stop(*_a, **kwargs):
        stopped.append(str(kwargs.get("executor_id") or ""))
        return {"status": "ok"}

    open_state = [
        {
            "executor_id": "old-long",
            "status": "RUNNING",
            "side": "BUY",
            "config": {"side": "BUY", "controller_id": "tv_webhook_sp"},
        }
    ]

    async def fake_open(*_a, **_k):
        return list(open_state)

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=fake_stop,
        list_open_executors=fake_open,
        get_mid_price=None,
        flip_timeout_sec=0.5,
        flip_poll_sec=0.05,
    )

    # After stop, exchange is flat so wait-until-flat succeeds.
    async def fake_open_then_clear(*_a, **_k):
        if stopped:
            return []
        return list(open_state)

    async def fake_positions(*, strategy=None, **_k):
        return []

    svc.list_open_executors = fake_open_then_clear
    svc.fetch_positions = fake_positions

    result = asyncio.run(
        svc.handle_alert(
            strategy,
            {"action": "sell", "symbol": "BTCUSD", "alert_id": "sp-1", "price": 50000},
        )
    )
    assert result["status"] == "entered"
    assert stopped[0] == "old-long"
    assert len(created) == 1
    ledger = (tmp_path / "tv_side_parse" / "trades.jsonl").read_text()
    events = [json.loads(line) for line in ledger.strip().splitlines() if line.strip()]
    assert any(e.get("event") == "flip_close" for e in events)


def test_flip_mode_defaults_to_sequential():
    from condor.webhook.models import FlipMode, TrailingStop, WebhookStrategy, strategy_from_dict

    s = WebhookStrategy(
        strategy_id="s1",
        name="s1",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
    )
    assert s.flip_mode == FlipMode.SEQUENTIAL

    loaded = strategy_from_dict(
        {
            "strategy_id": "s2",
            "name": "s2",
            "server": "local",
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "leverage": 20,
            "margin_quote": 1.0,
            "take_profit": 0.2,
            "stop_loss": 0.4,
            "trailing_stop": {"activation_price": 0.1, "trailing_delta": 0.025},
        }
    )
    assert loaded.flip_mode == FlipMode.SEQUENTIAL
    assert loaded.to_public_dict()["flip_mode"] == "sequential"


def test_legacy_sequential_flip_blocks_create_while_hl_still_open(tmp_path):
    import asyncio

    from condor.webhook.models import FlipMode
    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_fast_flip",
        name="FF",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
        dry_run=False,
        controller_id="tv_webhook_ff",
        max_open_positions=1,
        cooldown_sec=0,
        on_opposite_signal=OppositeSignalPolicy.CLOSE_AND_FLIP,
        flip_mode=FlipMode.SEQUENTIAL,
    )
    created: list[object] = []
    stopped: list[str] = []
    keep_flags: list[bool] = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "new-short"}

    async def fake_stop(*_a, **kwargs):
        stopped.append(str(kwargs.get("executor_id") or ""))
        keep_flags.append(bool(kwargs.get("keep_position")))
        return {"status": "ok"}

    async def fake_open(*_a, **_k):
        return [
            {
                "executor_id": "old-long",
                "status": "RUNNING",
                "side": "BUY",
                "config": {"side": "BUY"},
            }
        ]

    async def still_long(*, strategy=None, **_k):
        return [
            {
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "amount": 0.01,
                "side": "LONG",
            }
        ]

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=fake_stop,
        list_open_executors=fake_open,
        get_mid_price=None,
        fetch_positions=still_long,
        flip_timeout_sec=0.2,
        flip_poll_sec=0.05,
    )
    result = asyncio.run(
        svc.handle_alert(
            strategy,
            {"action": "sell", "symbol": "BTCUSD", "alert_id": "ff-1", "price": 50000},
        )
    )
    assert result["status"] == "error"
    assert "hl_not_flat" in str(result.get("error") or "")
    assert "old-long" in stopped
    assert keep_flags[0] is False
    assert created == []


def test_legacy_hl_native_flip_keeps_position_and_creates_immediately(tmp_path):
    import asyncio

    from condor.webhook.models import FlipMode
    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_native_flip",
        name="NF",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
        dry_run=False,
        controller_id="tv_webhook_nf",
        max_open_positions=1,
        cooldown_sec=0,
        on_opposite_signal=OppositeSignalPolicy.CLOSE_AND_FLIP,
        flip_mode=FlipMode.HL_NATIVE,
    )
    created: list[object] = []
    keep_flags: list[bool] = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "new-short"}

    async def fake_stop(*_a, **kwargs):
        keep_flags.append(bool(kwargs.get("keep_position")))
        return {"status": "ok"}

    async def fake_open(*_a, **_k):
        return [
            {
                "executor_id": "old-long",
                "status": "RUNNING",
                "side": "BUY",
                "config": {"side": "BUY"},
            }
        ]

    async def still_long(*, strategy=None, **_k):
        return [
            {
                "connector_name": "hyperliquid_perpetual",
                "trading_pair": "BTC-USD",
                "amount": 0.01,
                "side": "LONG",
            }
        ]

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=fake_stop,
        list_open_executors=fake_open,
        get_mid_price=None,
        fetch_positions=still_long,
    )
    result = asyncio.run(
        svc.handle_alert(
            strategy,
            {"action": "sell", "symbol": "BTCUSD", "alert_id": "nf-1", "price": 50000},
        )
    )
    assert result["status"] == "entered"
    assert keep_flags[0] is True
    assert created


def test_legacy_buy_string_same_side_is_noop(tmp_path):
    import asyncio

    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_same_buy",
        name="SB",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
        dry_run=False,
        controller_id="tv_webhook_sb",
        max_open_positions=1,
        cooldown_sec=0,
    )
    created: list[object] = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "nope"}

    async def fake_open(*_a, **_k):
        return [
            {
                "executor_id": "old-long",
                "status": "RUNNING",
                "side": "BUY",
                "config": {"side": "BUY"},
            }
        ]

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        list_open_executors=fake_open,
    )
    result = asyncio.run(
        svc.handle_alert(
            strategy,
            {"action": "buy", "symbol": "BTCUSD", "alert_id": "sb-1", "price": 50000},
        )
    )
    assert result["status"] == "ignored_same_side"
    assert created == []


def test_legacy_stop_error_dict_aborts_flip(tmp_path):
    import asyncio

    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_stop_err",
        name="SE",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
        dry_run=False,
        controller_id="tv_webhook_se",
        max_open_positions=1,
        cooldown_sec=0,
        on_opposite_signal=OppositeSignalPolicy.CLOSE_AND_FLIP,
    )
    created: list[object] = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "should-not"}

    async def fake_stop(*_a, **_k):
        return {"status": "error", "message": "Executor not found"}

    async def fake_open(*_a, **_k):
        return [
            {
                "executor_id": "zombie",
                "status": "RUNNING",
                "side": "BUY",
                "config": {"side": "BUY"},
            }
        ]

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=fake_stop,
        list_open_executors=fake_open,
    )
    result = asyncio.run(
        svc.handle_alert(
            strategy,
            {"action": "sell", "symbol": "BTCUSD", "alert_id": "se-1", "price": 50000},
        )
    )
    assert result["status"] == "error"
    assert "stop" in str(result.get("error", "")).lower()
    assert created == []
