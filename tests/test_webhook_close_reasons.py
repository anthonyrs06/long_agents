"""TDD: overlay Hummingbot EARLY_STOP with signal_flip when Condor flipped."""

from __future__ import annotations

import json
from pathlib import Path

from condor.webhook.close_reasons import (
    SIGNAL_FLIP,
    load_close_reasons,
    overlay_close_type,
    record_close_reasons,
)


def test_overlay_early_stop_becomes_signal_flip():
    reasons = {"ex-1": SIGNAL_FLIP}
    assert overlay_close_type("early_stop", "ex-1", reasons) == "signal_flip"
    assert overlay_close_type("CloseType.EARLY_STOP", "ex-1", reasons) == "signal_flip"
    assert overlay_close_type("5", "ex-1", reasons) == "signal_flip"


def test_overlay_does_not_replace_tp_or_unrelated():
    reasons = {"ex-1": SIGNAL_FLIP}
    assert overlay_close_type("take_profit", "ex-1", reasons) == "take_profit"
    assert overlay_close_type("early_stop", "other", reasons) == "early_stop"
    assert overlay_close_type("early_stop", "ex-1", {}) == "early_stop"


def test_record_and_load_roundtrip(tmp_path: Path):
    record_close_reasons(["a", "b"], SIGNAL_FLIP, root=tmp_path)
    loaded = load_close_reasons(root=tmp_path)
    assert loaded["a"] == SIGNAL_FLIP
    assert loaded["b"] == SIGNAL_FLIP


def test_load_merges_ledger_flip_close(tmp_path: Path):
    strat = tmp_path / "s1"
    strat.mkdir()
    (strat / "trades.jsonl").write_text(
        json.dumps(
            {"event": "flip_close", "closed_ids": ["from-ledger"]}
        )
        + "\n",
        encoding="utf-8",
    )
    loaded = load_close_reasons(root=tmp_path)
    assert loaded["from-ledger"] == SIGNAL_FLIP


def test_build_executor_info_overlays_signal_flip():
    from condor.web.routes.executors import _build_executor_info

    info = _build_executor_info(
        {
            "id": "ex-1",
            "status": "terminated",
            "close_type": "early_stop",
            "config": {"type": "position_executor", "connector_name": "hyperliquid_perpetual"},
        },
        {"ex-1": SIGNAL_FLIP},
    )
    assert info is not None
    assert info.close_type == "signal_flip"

    other = _build_executor_info(
        {
            "id": "ex-manual",
            "status": "terminated",
            "close_type": "early_stop",
            "config": {"type": "position_executor"},
        },
        {"ex-1": SIGNAL_FLIP},
    )
    assert other is not None
    assert other.close_type == "early_stop"


def test_legacy_flip_records_signal_flip(tmp_path: Path):
    import asyncio

    from condor.webhook.models import OppositeSignalPolicy, TrailingStop, WebhookStrategy
    from condor.webhook.service import WebhookEntryService

    strategy = WebhookStrategy(
        strategy_id="tv_flip_label",
        name="FL",
        server="local",
        connector_name="hyperliquid_perpetual",
        trading_pair="BTC-USD",
        leverage=20,
        margin_quote=1.0,
        take_profit=0.2,
        stop_loss=0.4,
        trailing_stop=TrailingStop(activation_price=0.1, trailing_delta=0.025),
        dry_run=False,
        controller_id="tv_webhook_fl",
        max_open_positions=1,
        cooldown_sec=0,
        on_opposite_signal=OppositeSignalPolicy.CLOSE_AND_FLIP,
    )
    stopped: list[str] = []

    async def fake_create(*_a, **_k):
        return {"executor_id": "new-short"}

    async def fake_stop(*_a, **kwargs):
        stopped.append(str(kwargs.get("executor_id") or ""))
        return {"status": "ok"}

    open_state = [
        {
            "executor_id": "old-long",
            "status": "RUNNING",
            "side": "BUY",
            "config": {"side": "BUY", "controller_id": "tv_webhook_fl"},
        }
    ]

    svc = WebhookEntryService(
        trades_root=tmp_path,
        create_executor=fake_create,
        stop_executor=fake_stop,
        get_mid_price=None,
        flip_timeout_sec=0.5,
        flip_poll_sec=0.05,
    )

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
            {"action": "sell", "symbol": "BTCUSD", "alert_id": "fl-1", "price": 50000},
        )
    )
    assert result["status"] == "entered"
    reasons = load_close_reasons(root=tmp_path)
    assert reasons["old-long"] == SIGNAL_FLIP
