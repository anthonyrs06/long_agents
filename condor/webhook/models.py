"""Webhook strategy models and validation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

from condor.webhook.intervals import candle_key, normalize_chart_interval


class OppositeSignalPolicy(str, Enum):
    CLOSE_AND_FLIP = "close_and_flip"
    BLOCK = "block"
    IGNORE = "ignore"


class FlipMode(str, Enum):
    """How close_and_flip interacts with Hyperliquid one-way netting.

    sequential: stop-close (reduce-only), wait until HL flat, then OPEN — default.
    hl_native: stop manager with keep_position=True; new OPEN is the flatten/reverse.
    """

    HL_NATIVE = "hl_native"
    SEQUENTIAL = "sequential"


@dataclass
class TrailingStop:
    activation_price: float
    trailing_delta: float

    def to_dict(self) -> dict[str, float]:
        return {
            "activation_price": float(self.activation_price),
            "trailing_delta": float(self.trailing_delta),
        }


@dataclass
class ContextPrefs:
    heikin_ashi: bool = True
    target_trend: bool = True
    candles_raw: list[str] = field(default_factory=lambda: ["1m", "5m", "15m"])
    order_book: bool = True
    funding: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "heikin_ashi": self.heikin_ashi,
            "target_trend": self.target_trend,
            "candles_raw": list(self.candles_raw),
            "order_book": self.order_book,
            "funding": self.funding,
        }


@dataclass
class WebhookStrategy:
    strategy_id: str
    name: str
    server: str
    connector_name: str
    trading_pair: str
    leverage: int
    margin_quote: float
    take_profit: float
    stop_loss: float
    trailing_stop: TrailingStop
    secret_hash: str = ""
    secret: str = ""  # recoverable for Webhooks UI / TradingView URL (JWT CRUD only)
    controller_id: str = ""
    time_limit_sec: int | None = None
    on_opposite_signal: OppositeSignalPolicy = OppositeSignalPolicy.CLOSE_AND_FLIP
    flip_mode: FlipMode = FlipMode.SEQUENTIAL
    max_open_positions: int = 1
    cooldown_sec: int = 300
    chart_interval: str = ""
    enabled: bool = True
    dry_run: bool = False
    account_name: str = "master_account"
    context: ContextPrefs = field(default_factory=ContextPrefs)

    def __post_init__(self) -> None:
        if not self.controller_id:
            self.controller_id = f"tv_webhook_{self.strategy_id}"
        if isinstance(self.on_opposite_signal, str):
            self.on_opposite_signal = OppositeSignalPolicy(self.on_opposite_signal)
        if isinstance(self.flip_mode, str):
            self.flip_mode = FlipMode(self.flip_mode)
        if isinstance(self.trailing_stop, dict):
            self.trailing_stop = TrailingStop(**self.trailing_stop)
        if isinstance(self.context, dict):
            self.context = ContextPrefs(**{
                k: v for k, v in self.context.items() if k in ContextPrefs.__dataclass_fields__
            })
        if self.chart_interval:
            self.chart_interval = normalize_chart_interval(self.chart_interval)

    @property
    def notional_quote(self) -> float:
        """Position size in quote = margin × leverage."""
        return float(self.margin_quote) * max(int(self.leverage), 1)

    def to_public_dict(self, *, include_secret_hint: bool = False) -> dict[str, Any]:
        data = {
            "strategy_id": self.strategy_id,
            "name": self.name,
            "server": self.server,
            "connector_name": self.connector_name,
            "trading_pair": self.trading_pair,
            "leverage": self.leverage,
            "margin_quote": self.margin_quote,
            "notional_quote": self.notional_quote,
            "take_profit": self.take_profit,
            "stop_loss": self.stop_loss,
            "trailing_stop": self.trailing_stop.to_dict(),
            "controller_id": self.controller_id,
            "time_limit_sec": self.time_limit_sec,
            "on_opposite_signal": self.on_opposite_signal.value,
            "flip_mode": self.flip_mode.value,
            "max_open_positions": self.max_open_positions,
            "cooldown_sec": self.cooldown_sec,
            "chart_interval": self.chart_interval,
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "account_name": self.account_name,
            "context": self.context.to_dict(),
            "has_secret": bool(self.secret_hash or self.secret),
        }
        if include_secret_hint:
            data["secret_masked"] = "••••••••" if (self.secret_hash or self.secret) else None
            if self.secret:
                data["secret"] = self.secret
        return data

    def to_storage_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["on_opposite_signal"] = self.on_opposite_signal.value
        d["flip_mode"] = self.flip_mode.value
        d["trailing_stop"] = self.trailing_stop.to_dict()
        d["context"] = self.context.to_dict()
        # Derived notional for older readers / audits (margin_quote is source of truth).
        d["notional_quote"] = self.notional_quote
        return d


def validate_strategy(strategy: WebhookStrategy) -> None:
    if not strategy.strategy_id or not strategy.strategy_id.replace("_", "").replace("-", "").isalnum():
        raise ValueError("strategy_id must be alphanumeric (underscores/hyphens ok)")
    if strategy.leverage < 1:
        raise ValueError("leverage must be >= 1")
    if strategy.margin_quote <= 0:
        raise ValueError("margin_quote must be > 0")
    if strategy.take_profit <= 0 or strategy.stop_loss <= 0:
        raise ValueError("take_profit and stop_loss must be > 0")
    ts = strategy.trailing_stop
    if ts.activation_price <= 0 or ts.trailing_delta <= 0:
        raise ValueError("trailing stop activation_price and trailing_delta must both be > 0")
    if strategy.max_open_positions < 1:
        raise ValueError("max_open_positions must be >= 1")
    if strategy.cooldown_sec < 0:
        raise ValueError("cooldown_sec must be >= 0")
    if isinstance(strategy.flip_mode, str):
        strategy.flip_mode = FlipMode(strategy.flip_mode)
    if strategy.flip_mode not in FlipMode:
        raise ValueError("flip_mode must be sequential or hl_native")
    if strategy.chart_interval:
        strategy.chart_interval = normalize_chart_interval(strategy.chart_interval)
        key = candle_key(strategy.chart_interval)
        if key and key not in strategy.context.candles_raw:
            strategy.context.candles_raw = list(strategy.context.candles_raw) + [key]
    # Force HA/TT on for retros
    strategy.context.heikin_ashi = True
    strategy.context.target_trend = True


def strategy_from_dict(data: dict[str, Any]) -> WebhookStrategy:
    payload = dict(data)
    ts = payload.get("trailing_stop") or {}
    payload["trailing_stop"] = TrailingStop(
        activation_price=float(ts.get("activation_price", 0)),
        trailing_delta=float(ts.get("trailing_delta", 0)),
    )
    ctx = payload.get("context") or {}
    payload["context"] = ContextPrefs(
        heikin_ashi=bool(ctx.get("heikin_ashi", True)),
        target_trend=bool(ctx.get("target_trend", True)),
        candles_raw=list(ctx.get("candles_raw") or ["1m", "5m", "15m"]),
        order_book=bool(ctx.get("order_book", True)),
        funding=bool(ctx.get("funding", True)),
    )
    leverage = max(int(payload.get("leverage") or 1), 1)
    if payload.get("margin_quote") is not None:
        payload["margin_quote"] = float(payload["margin_quote"])
    elif payload.get("notional_quote") is not None:
        # Legacy YAML stored position notional; convert to margin.
        payload["margin_quote"] = float(payload["notional_quote"]) / leverage
    payload.pop("notional_quote", None)
    known = set(WebhookStrategy.__dataclass_fields__)
    filtered = {k: v for k, v in payload.items() if k in known}
    if "flip_mode" in filtered and isinstance(filtered["flip_mode"], str):
        filtered["flip_mode"] = FlipMode(filtered["flip_mode"])
    strategy = WebhookStrategy(**filtered)
    validate_strategy(strategy)
    return strategy
