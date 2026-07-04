"""Target Trend (Big Beluga) — advisory trend state for the Fable brain.

Pure-python port of hummingbot-api's target_trend controller indicator
(Pine v5): an ATR-banded SMA channel whose crosses flip a persistent
bullish/bearish trend state. Computed on 15m (trading frame) and 1h
(higher-timeframe confirmation) candles each tick.

ADVISORY ONLY: alignment/divergence with regime_radar is evidence for
entries and memory rules — it never overrides the chop gate.
"""

from pydantic import BaseModel, Field
from telegram.ext import ContextTypes

from config_manager import get_client
from condor.trading_agent.indicators import (
    TT_MIN_BARS,
    drop_unconfirmed_candle,
    target_trend,
)

_INTERVALS = (("15m", 900), ("1h", 3600))
_FETCH_RECORDS = 650  # TT_MIN_BARS (400) + RMA convergence margin


class Config(BaseModel):
    """Target Trend (Big Beluga) state on 15m + 1h candles. Advisory only."""
    connector_name: str = Field(default="hyperliquid_perpetual", description="Exchange connector")
    trading_pair: str = Field(default="BTC-USD", description="Trading pair")
    length: int = Field(default=10, description="SMA length for the band channel")


def _try_get(d, *keys, default=None):
    if not isinstance(d, dict):
        return default
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def _normalize_candles(raw) -> list[dict]:
    if isinstance(raw, dict):
        raw = raw.get("data") or raw.get("candles") or raw.get("result") or []
    norm = []
    for c in raw or []:
        try:
            if isinstance(c, dict):
                norm.append({
                    "ts": _try_get(c, "timestamp", "t", "time", default=""),
                    "o": float(_try_get(c, "open", "o", default=0)),
                    "h": float(_try_get(c, "high", "h", default=0)),
                    "l": float(_try_get(c, "low", "l", default=0)),
                    "c": float(_try_get(c, "close", "c", default=0)),
                    "v": float(_try_get(c, "volume", "v", default=0)),
                })
            elif isinstance(c, (list, tuple)) and len(c) >= 6:
                norm.append({
                    "ts": c[0], "o": float(c[1]), "h": float(c[2]),
                    "l": float(c[3]), "c": float(c[4]), "v": float(c[5]),
                })
        except (TypeError, ValueError):
            continue
    return norm


def _bars_to_hours(bars: int, interval_sec: int) -> str:
    hours = bars * interval_sec / 3600
    return f"~{hours:.1f}h"



def _staleness_suffix(candles: list[dict], interval_sec: int, now: float | None = None) -> str:
    """" — STALE: ..." when the newest confirmed bar is older than 3x interval.

    Turns a frozen feed (15M_FEED_DARK incident: bar count stuck for hours)
    into an explicit fact the agent can journal instead of inferring.
    """
    if not candles or not interval_sec:
        return ""
    if now is None:
        import time

        now = time.time()
    try:
        ts = float(candles[-1].get("ts") or 0)
    except (TypeError, ValueError):
        return ""
    if ts > 1e12:
        ts /= 1000.0
    age = now - ts
    if age <= 3 * interval_sec:
        return ""
    return f" — STALE: last bar {age / 3600:.1f}h old, feed frozen"


def _format_line(interval: str, interval_sec: int, state: dict | None, have: int) -> str:
    if state is None:
        return f"{interval}: n/a (need ~{TT_MIN_BARS} confirmed bars, have {have})"
    if state["trend"] == 0:
        return f"{interval}: NO REGIME yet (no band cross in available history)"

    label = "BULLISH" if state["trend"] == 1 else "BEARISH"
    since = state["bars_since_flip"]
    since_str = (
        f"for {since} bars ({_bars_to_hours(since, interval_sec)})"
        if since is not None
        else "(flip age unknown)"
    )
    band = state["band"]
    dist = state["close_vs_band_pct"]
    flip = "no"
    if state["signal_up"]:
        flip = "BUY signal"
    elif state["signal_dn"]:
        flip = "SELL signal"
    return (
        f"{interval}: {label} {since_str} | band(stop) {band:.1f} | "
        f"close vs band {dist:+.2f}% | flip this bar: {flip}"
    )


async def run(config: Config, context: ContextTypes.DEFAULT_TYPE) -> str:
    client = await get_client(context._chat_id, context=context)
    if not client:
        return "TARGET TREND: n/a — No server available"

    async def fetch(interval: str) -> list[dict]:
        try:
            resp = await client.market_data.get_candles(
                connector_name=config.connector_name,
                trading_pair=config.trading_pair,
                interval=interval,
                max_records=_FETCH_RECORDS,
            )
            return _normalize_candles(resp)
        except Exception:
            return []

    lines = [f"TARGET TREND (Big Beluga, length {config.length}) — {config.trading_pair}"]
    for interval, interval_sec in _INTERVALS:
        candles = drop_unconfirmed_candle(await fetch(interval), interval_sec)
        state = None
        if len(candles) >= TT_MIN_BARS:
            state = target_trend(
                [c["h"] for c in candles],
                [c["l"] for c in candles],
                [c["c"] for c in candles],
                length=config.length,
            )
        lines.append(
            _format_line(interval, interval_sec, state, len(candles))
            + _staleness_suffix(candles, interval_sec)
        )

    lines.append(
        "Interpretation: ADVISORY context — alignment/divergence with "
        "regime_radar is evidence, not a gate."
    )
    return "\n".join(lines)
