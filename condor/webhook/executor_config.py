"""Build Hummingbot position_executor configs for webhook strategies."""

from __future__ import annotations

from typing import Any

from condor.webhook.models import WebhookStrategy, validate_strategy


def _margin_roi_to_hb_price_pct(margin_roi: float, leverage: int) -> float:
    """Convert UI/YAML % ROI on margin to Hummingbot price/notional %."""
    if leverage < 1:
        raise ValueError("leverage must be >= 1")
    hb = float(margin_roi) / float(leverage)
    if hb <= 0:
        raise ValueError("converted barrier must be > 0")
    return hb


def build_position_executor_config(
    strategy: WebhookStrategy,
    *,
    side: int,
    mid_price: float,
) -> dict[str, Any]:
    validate_strategy(strategy)
    if mid_price <= 0:
        raise ValueError("mid_price must be > 0")
    leverage = int(strategy.leverage)
    if leverage < 1:
        raise ValueError("leverage must be >= 1")

    # Position notional = margin × leverage (same as trading-agent sizing).
    amount = round(strategy.notional_quote / mid_price, 6)

    hb_sl = _margin_roi_to_hb_price_pct(strategy.stop_loss, leverage)
    hb_tp = _margin_roi_to_hb_price_pct(strategy.take_profit, leverage)
    hb_act = _margin_roi_to_hb_price_pct(strategy.trailing_stop.activation_price, leverage)
    hb_delta = _margin_roi_to_hb_price_pct(strategy.trailing_stop.trailing_delta, leverage)

    tbc: dict[str, Any] = {
        "stop_loss": hb_sl,
        "take_profit": hb_tp,
        "open_order_type": 1,
        "take_profit_order_type": 1,
        "stop_loss_order_type": 1,
        "trailing_stop": {
            "activation_price": hb_act,
            "trailing_delta": hb_delta,
        },
    }
    if strategy.time_limit_sec and strategy.time_limit_sec > 0:
        tbc["time_limit"] = int(strategy.time_limit_sec)
        tbc["time_limit_order_type"] = 1
    return {
        "type": "position_executor",
        "connector_name": strategy.connector_name,
        "trading_pair": strategy.trading_pair,
        "side": int(side),
        "amount": amount,
        "leverage": leverage,
        "controller_id": strategy.controller_id,
        "triple_barrier_config": tbc,
        # Audit metadata (not required by Hummingbot; stripped by callers if needed).
        "barrier_conversion": {
            "leverage": leverage,
            "margin_roi": {
                "take_profit": float(strategy.take_profit),
                "stop_loss": float(strategy.stop_loss),
                "trailing_stop": strategy.trailing_stop.to_dict(),
            },
            "hb_price_pct": {
                "take_profit": hb_tp,
                "stop_loss": hb_sl,
                "trailing_stop": {
                    "activation_price": hb_act,
                    "trailing_delta": hb_delta,
                },
            },
        },
    }
