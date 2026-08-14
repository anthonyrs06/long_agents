"""TradingView chart-interval tokens for webhook strategies."""

from __future__ import annotations

from typing import Any

# Canonical TV tokens (same strings TV puts in {{interval}}).
CANONICAL = ("1", "3", "5", "15", "30", "45", "60", "120", "180", "240", "D", "W")

_ALIASES = {
    "1m": "1",
    "3m": "3",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "45m": "45",
    "60m": "60",
    "1h": "60",
    "2h": "120",
    "3h": "180",
    "4h": "240",
    "1d": "D",
    "d": "D",
    "1w": "W",
    "w": "W",
}

_BAR_SECONDS = {
    "1": 60,
    "3": 180,
    "5": 300,
    "15": 900,
    "30": 1800,
    "45": 2700,
    "60": 3600,
    "120": 7200,
    "180": 10800,
    "240": 14400,
    "D": 86400,
    "W": 604800,
}

_DISPLAY = {
    "1": "1m",
    "3": "3m",
    "5": "5m",
    "15": "15m",
    "30": "30m",
    "45": "45m",
    "60": "1h",
    "120": "2h",
    "180": "3h",
    "240": "4h",
    "D": "D",
    "W": "W",
}

_CANDLE = {
    "1": "1m",
    "3": "3m",
    "5": "5m",
    "15": "15m",
    "30": "30m",
    "45": "45m",
    "60": "1h",
    "120": "2h",
    "180": "3h",
    "240": "4h",
    "D": "1d",
    "W": "1w",
}


def normalize_chart_interval(raw: Any) -> str:
    """Return canonical TV token, or '' if unset. Raise on unknown non-empty values."""
    if raw is None:
        return ""
    token = str(raw).strip()
    if not token:
        return ""
    key = token.upper() if token.upper() in {"D", "W"} else token.lower()
    if token in CANONICAL:
        return token
    if token.upper() in CANONICAL:
        return token.upper()
    mapped = _ALIASES.get(key) or _ALIASES.get(token.lower())
    if mapped:
        return mapped
    raise ValueError(f"invalid chart_interval: {raw!r} (expected TV interval like 1, 15, 60, 1h, D)")


def bar_seconds(interval: str) -> int:
    canon = normalize_chart_interval(interval)
    if not canon:
        return 0
    return int(_BAR_SECONDS[canon])


def display_label(interval: str) -> str:
    canon = normalize_chart_interval(interval)
    if not canon:
        return ""
    return _DISPLAY[canon]


def candle_key(interval: str) -> str:
    canon = normalize_chart_interval(interval)
    if not canon:
        return ""
    return _CANDLE[canon]


def interval_event_fields(
    *,
    alert_interval: str | None,
    chart_interval: str,
) -> dict[str, Any]:
    """Warn-only mismatch fields for ledger / activity events."""
    chart = normalize_chart_interval(chart_interval) if chart_interval else ""
    try:
        alert = normalize_chart_interval(alert_interval) if alert_interval else ""
    except ValueError:
        alert = str(alert_interval or "").strip()
        return {
            "interval_mismatch": bool(chart and alert),
            "alert_interval": alert,
            "chart_interval": chart,
        }
    mismatch = bool(chart and alert and chart != alert)
    return {
        "interval_mismatch": mismatch,
        "alert_interval": alert or None,
        "chart_interval": chart or None,
    }
