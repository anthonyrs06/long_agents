"""Normalize Hummingbot / Condor executor side values to TradeType ints (1=buy, 2=sell)."""

from __future__ import annotations

from typing import Any


def parse_executor_side(raw: Any) -> int | None:
    """Parse side from int, numeric string, or BUY/SELL/long/short labels.

    Hummingbot active executors often expose ``"BUY"`` / ``"SELL"`` (and may
    nest the same under ``config.side``). Terminated DB rows may still use ``1``/``2``.
    """
    if raw is None:
        return None
    if raw in (1, "1", "buy", "long", "BUY", "LONG"):
        return 1
    if raw in (2, "2", "sell", "short", "SELL", "SHORT"):
        return 2
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in {"buy", "long"}:
            return 1
        if key in {"sell", "short"}:
            return 2
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    if n in (1, 2):
        return n
    return None


def executor_side_from_dict(ex: dict[str, Any]) -> int | None:
    """Extract side from an executor dict (config preferred, then top-level)."""
    cfg = ex.get("config")
    if isinstance(cfg, dict) and cfg.get("side") is not None:
        parsed = parse_executor_side(cfg.get("side"))
        if parsed is not None:
            return parsed
    return parse_executor_side(ex.get("side"))
