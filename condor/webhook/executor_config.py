"""Build Hummingbot position_executor configs for webhook strategies."""

from __future__ import annotations

from typing import Any

from condor.webhook.models import WebhookStrategy, validate_strategy


def build_position_executor_config(
    strategy: WebhookStrategy,
    *,
    side: int,
    mid_price: float,
) -> dict[str, Any]:
    validate_strategy(strategy)
    if mid_price <= 0:
        raise ValueError("mid_price must be > 0")
    # Position notional = margin × leverage (same as trading-agent sizing).
    amount = round(strategy.notional_quote / mid_price, 6)
    tbc: dict[str, Any] = {
        "stop_loss": float(strategy.stop_loss),
        "take_profit": float(strategy.take_profit),
        "open_order_type": 1,
        "take_profit_order_type": 1,
        "stop_loss_order_type": 1,
        "trailing_stop": strategy.trailing_stop.to_dict(),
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
        "leverage": int(strategy.leverage),
        "controller_id": strategy.controller_id,
        "triple_barrier_config": tbc,
    }
