"""TDD: chart_interval normalize, cooldown-on-flip, mismatch warn-only."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from condor.webhook.intervals import (
    bar_seconds,
    candle_key,
    display_label,
    interval_event_fields,
    normalize_chart_interval,
)
from condor.webhook.models import OppositeSignalPolicy, TrailingStop, WebhookStrategy, strategy_from_dict
from condor.webhook.parse import parse_tradingview_alert


def test_normalize_aliases():
    assert normalize_chart_interval("1m") == "1"
    assert normalize_chart_interval("1") == "1"
    assert normalize_chart_interval("3m") == "3"
    assert normalize_chart_interval("15") == "15"
    assert normalize_chart_interval("1h") == "60"
    assert normalize_chart_interval("60") == "60"
    assert normalize_chart_interval("60m") == "60"
    assert normalize_chart_interval("4h") == "240"
    assert normalize_chart_interval("D") == "D"
    assert normalize_chart_interval("1d") == "D"


def test_normalize_empty_is_unset():
    assert normalize_chart_interval("") == ""
    assert normalize_chart_interval(None) == ""


def test_normalize_rejects_unknown():
    with pytest.raises(ValueError, match="chart_interval"):
        normalize_chart_interval("7")


def test_bar_seconds_and_labels():
    assert bar_seconds("1") == 60
    assert bar_seconds("3") == 180
    assert bar_seconds("15") == 900
    assert bar_seconds("60") == 3600
    assert bar_seconds("240") == 14400
    assert bar_seconds("D") == 86400
    assert display_label("1") == "1m"
    assert display_label("15") == "15m"
    assert display_label("60") == "1h"
    assert display_label("240") == "4h"
    assert display_label("D") == "D"
    assert candle_key("1") == "1m"
    assert candle_key("3") == "3m"
    assert candle_key("60") == "1h"
    assert candle_key("D") == "1d"


def test_strategy_from_dict_normalizes_chart_interval():
    s = strategy_from_dict(
        {
            "strategy_id": "tv_tf",
            "name": "TF",
            "server": "local",
            "connector_name": "hyperliquid_perpetual",
            "trading_pair": "BTC-USD",
            "leverage": 20,
            "margin_quote": 1.0,
            "take_profit": 0.2,
            "stop_loss": 0.4,
            "trailing_stop": {"activation_price": 0.1, "trailing_delta": 0.025},
            "chart_interval": "1h",
        }
    )
    assert s.chart_interval == "60"
    pub = s.to_public_dict()
    assert pub["chart_interval"] == "60"


def test_strategy_from_dict_missing_interval_is_unset():
    s = strategy_from_dict(
        {
            "strategy_id": "tv_old",
            "name": "Old",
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
    assert s.chart_interval == ""


def test_1min_tt_hook_yaml_is_15m():
    path = Path("config/webhook_strategies/1min_TT_hook.yml")
    data = __import__("yaml").safe_load(path.read_text())
    s = strategy_from_dict(data)
    assert s.chart_interval == "15"


def test_mismatch_fields_warn_only_when_both_present_and_differ():
    strategy = WebhookStrategy(
        strategy_id="s",
        name="s",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(0.1, 0.025),
        chart_interval="15",
    )
    alert = parse_tradingview_alert({"action": "buy", "interval": "1"})
    fields = interval_event_fields(alert_interval=alert.interval, chart_interval=strategy.chart_interval)
    assert fields["interval_mismatch"] is True
    assert fields["alert_interval"] == "1"
    assert fields["chart_interval"] == "15"

    match = interval_event_fields(alert_interval="15", chart_interval="15")
    assert match["interval_mismatch"] is False

    missing = interval_event_fields(alert_interval=None, chart_interval="15")
    assert missing["interval_mismatch"] is False


def _flip_strategy(**kw) -> WebhookStrategy:
    return WebhookStrategy(
        strategy_id="tv_cool",
        name="C",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(0.1, 0.025),
        dry_run=False,
        controller_id="tv_webhook_cool",
        max_open_positions=1,
        cooldown_sec=kw.pop("cooldown_sec", 900),
        chart_interval=kw.pop("chart_interval", "15"),
        on_opposite_signal=OppositeSignalPolicy.CLOSE_AND_FLIP,
        **kw,
    )


def test_legacy_cooldown_blocks_flip(tmp_path):
    from condor.webhook.service import WebhookEntryService

    created: list[object] = []
    stopped: list[str] = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "new-short"}

    async def fake_stop(*_a, **kwargs):
        stopped.append(str(kwargs.get("executor_id") or ""))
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

    async def fake_positions(*, strategy=None, **_k):
        return []

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=fake_stop,
        list_open_executors=fake_open,
        get_mid_price=None,
        fetch_positions=fake_positions,
        flip_timeout_sec=0.5,
        flip_poll_sec=0.05,
    )
    svc._last_entry_ts["tv_cool"] = __import__("time").time()

    result = asyncio.run(
        svc.handle_alert(
            _flip_strategy(),
            {"action": "sell", "symbol": "BTCUSD", "alert_id": "c1", "price": 50000, "interval": "15"},
        )
    )
    assert result["status"] == "cooldown"
    assert created == []
    assert stopped == []
    events = [
        json.loads(line)
        for line in (tmp_path / "tv_cool" / "trades.jsonl").read_text().splitlines()
        if line.strip()
    ]
    cool = [e for e in events if e.get("event") == "cooldown"]
    assert cool
    assert cool[0].get("would_have") == "flip"


def test_legacy_mismatch_still_enters(tmp_path):
    from condor.webhook.service import WebhookEntryService

    async def fake_create(*_a, **_k):
        return {"executor_id": "ex1"}

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        get_mid_price=None,
    )
    result = asyncio.run(
        svc.handle_alert(
            _flip_strategy(cooldown_sec=0),
            {"action": "buy", "symbol": "BTCUSD", "alert_id": "m1", "price": 50000, "interval": "1"},
        )
    )
    assert result["status"] == "entered"
    events = [
        json.loads(line)
        for line in (tmp_path / "tv_cool" / "trades.jsonl").read_text().splitlines()
        if line.strip()
    ]
    entry = next(e for e in events if e.get("event") == "entry")
    assert entry.get("interval_mismatch") is True
    assert entry.get("alert_interval") == "1"
    assert entry.get("chart_interval") == "15"


def test_legacy_cooldown_zero_allows_immediate_flip(tmp_path):
    from condor.webhook.service import WebhookEntryService

    created: list[object] = []
    stopped: list[str] = []

    async def fake_create(*_a, **_k):
        created.append(True)
        return {"executor_id": "new-short"}

    async def fake_stop(*_a, **kwargs):
        stopped.append(str(kwargs.get("executor_id") or ""))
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

    async def fake_positions(*, strategy=None, **_k):
        return []

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=fake_stop,
        list_open_executors=fake_open,
        get_mid_price=None,
        fetch_positions=fake_positions,
        flip_timeout_sec=0.5,
        flip_poll_sec=0.05,
    )
    svc._last_entry_ts["tv_cool"] = __import__("time").time()

    result = asyncio.run(
        svc.handle_alert(
            _flip_strategy(cooldown_sec=0),
            {"action": "sell", "symbol": "BTCUSD", "alert_id": "z1", "price": 50000, "interval": "15"},
        )
    )
    assert result["status"] != "cooldown"
    assert stopped[0] == "old-long"
    assert created
