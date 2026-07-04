"""Target Trend (Big Beluga) — advisory trend state for the Fable HA brain.

Pure-python port of hummingbot-api's target_trend controller indicator
(Pine v5): an ATR-banded SMA channel whose crosses flip a persistent
bullish/bearish trend state. Computed on 5m (faster reference), 15m
(trading frame) and 1h (higher-timeframe confirmation) candles each tick.
The lead-up-to-flip read is emitted on the 15m trading frame only.

Heikin Ashi mode (candle_type="heikin_ashi"): the TT channel and flip
signals are computed on HA-transformed candles — smoother regime, fewer
whipsaw flips, but flips print slightly later than on raw candles. Band
levels are then in HA price space (close to, but not exactly, raw price).

ADVISORY context: the agent reasons over this alongside the market
snapshot — it is not a hard gate.
"""

from pydantic import BaseModel, Field
from telegram.ext import ContextTypes

from config_manager import get_client
from condor.trading_agent.indicators import (
    TT_MIN_BARS,
    drop_unconfirmed_candle,
    heikin_ashi,
    target_trend,
    target_trend_flip_proximity,
)

_INTERVALS = (("5m", 300), ("15m", 900), ("1h", 3600))
_FETCH_RECORDS = 650  # TT_MIN_BARS (400) + RMA convergence margin


class Config(BaseModel):
    """Target Trend (Big Beluga) state on 15m + 1h candles. Advisory only."""
    connector_name: str = Field(default="hyperliquid_perpetual", description="Exchange connector")
    trading_pair: str = Field(default="BTC-USD", description="Trading pair")
    length: int = Field(default=10, description="SMA length for the band channel")
    candle_type: str = Field(
        default="standard",
        description='"standard" or "heikin_ashi" (HA: channel + flips computed on HA candles)',
    )


def _to_ha(candles: list[dict]) -> list[dict]:
    """Return copies of candles with o/h/l/c replaced by Heikin Ashi values."""
    if not candles:
        return candles
    ha_o, ha_h, ha_l, ha_c = heikin_ashi(
        [c["o"] for c in candles],
        [c["h"] for c in candles],
        [c["l"] for c in candles],
        [c["c"] for c in candles],
    )
    return [
        {**c, "o": ha_o[i], "h": ha_h[i], "l": ha_l[i], "c": ha_c[i]}
        for i, c in enumerate(candles)
    ]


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


def _bar_elapsed_pct(raw: list[dict], confirmed: list[dict], interval_sec: int, now: float | None = None) -> float | None:
    """Fraction of the in-progress bar elapsed (0-1), or None if no live bar.

    A live bar exists when ``drop_unconfirmed_candle`` removed one, i.e. the
    raw series is longer than the confirmed series.
    """
    if len(raw) <= len(confirmed) or not raw:
        return None
    if now is None:
        import time

        now = time.time()
    try:
        ts = float(raw[-1].get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if ts > 1e12:
        ts /= 1000.0
    if not ts or not interval_sec:
        return None
    return max(0.0, min(1.0, (now - ts) / interval_sec))


def _lead_up_line(raw: list[dict], confirmed: list[dict], interval_sec: int, length: int) -> str | None:
    """Provisional 'approaching flip' read on the forming bar (advisory)."""
    if len(confirmed) < TT_MIN_BARS:
        return None
    live_price = raw[-1]["c"] if raw else confirmed[-1]["c"]
    prox = target_trend_flip_proximity(
        [c["h"] for c in confirmed],
        [c["l"] for c in confirmed],
        [c["c"] for c in confirmed],
        live_price=live_price,
        length=length,
    )
    if not prox or prox["trigger_line"] is None or prox["live_dist_pct"] is None:
        return None

    elapsed = _bar_elapsed_pct(raw, confirmed, interval_sec)
    elapsed_str = f"bar {elapsed * 100:.0f}% elapsed" if elapsed is not None else "no live bar"
    flip = prox["expected_flip_dir"].upper()
    vel = prox["approach_velocity_pct"]
    vel_str = f"{vel:+.3f}%/bar" if vel is not None else "n/a"
    trend_str = "APPROACHING" if (vel is not None and vel > 0) else "drifting away"
    cross = "YES" if prox["provisional_cross"] else "no"
    return (
        f"15m LEAD-UP (provisional, {elapsed_str}): would flip {flip} | "
        f"trigger {prox['trigger_line']:.1f} | live {live_price:.1f} "
        f"({prox['live_dist_pct']:+.2f}% to flip) | {trend_str} (vel {vel_str}) | "
        f"provisional {flip} cross: {cross}"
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

    use_ha = config.candle_type == "heikin_ashi"
    title = f"TARGET TREND (Big Beluga, length {config.length}"
    title += ", HEIKIN ASHI candles) — " if use_ha else ") — "
    lines = [title + config.trading_pair]
    if use_ha:
        lines.append(
            "NOTE: channel + flips computed on Heikin Ashi candles — smoother "
            "regime, fewer whipsaws, flips confirm slightly LATER than raw. "
            "Band(stop) levels are in HA price space (≈ raw price, not exact)."
        )
    for interval, interval_sec in _INTERVALS:
        raw = await fetch(interval)
        candles = drop_unconfirmed_candle(raw, interval_sec)
        if use_ha:
            raw = _to_ha(raw)
            candles = _to_ha(candles)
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

        # 15m is the trading frame: add the provisional lead-up-to-flip read so
        # the brain can pre-position (arm an entry) as a flip forms.
        if interval == "15m":
            lead = _lead_up_line(raw, candles, interval_sec, config.length)
            if lead:
                lines.append(lead)

    lines.append(
        "Interpretation: confirmed state is the source of truth (PRIMARY bias). "
        "The 15m LEAD-UP is PROVISIONAL — a live bar can repaint before it "
        "closes — so only act on it with market/book confirmation; more "
        "bar-elapsed = less repaint room."
    )
    return "\n".join(lines)
