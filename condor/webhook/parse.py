"""Parse TradingView alert payloads."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class ParseError(ValueError):
    pass


_SIDE_MAP = {
    "buy": 1,
    "long": 1,
    "sell": 2,
    "short": 2,
}


@dataclass(frozen=True)
class ParsedAlert:
    side: int
    symbol: str
    alert_id: str
    tv_price: float | None
    interval: str | None
    raw: dict[str, Any]


def parse_tradingview_alert(payload: dict[str, Any] | Any) -> ParsedAlert:
    if not isinstance(payload, dict):
        raise ParseError("alert body must be a JSON object")
    action = str(payload.get("action") or payload.get("side") or "").strip().lower()
    if action not in _SIDE_MAP:
        raise ParseError(f"unknown action/side: {action!r} (expected buy/sell/long/short)")
    symbol = str(payload.get("symbol") or payload.get("ticker") or "").strip()
    alert_id = str(payload.get("alert_id") or payload.get("id") or "").strip()
    price_raw = payload.get("price")
    tv_price = float(price_raw) if price_raw is not None and price_raw != "" else None
    interval = payload.get("interval")
    return ParsedAlert(
        side=_SIDE_MAP[action],
        symbol=symbol,
        alert_id=alert_id,
        tv_price=tv_price,
        interval=str(interval) if interval is not None else None,
        raw=dict(payload),
    )
