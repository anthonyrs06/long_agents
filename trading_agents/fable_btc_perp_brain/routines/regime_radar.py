"""Regime radar — the chop gate for the Fable BTC perp brain.

Classifies the market into TRENDING_UP / TRENDING_DOWN / CHOP /
VOLATILE_NO_TREND from 15m and 1h candles. The strategy hard-gates all
entries on this verdict: anything other than a trending verdict means FLAT.
"""

from pydantic import BaseModel, Field
from telegram.ext import ContextTypes

from config_manager import get_client
from condor.trading_agent.indicators import (
    adx,
    atr,
    bollinger_bandwidth,
    choppiness,
    classify_regime,
    momentum_pct,
    percentile_rank,
    realized_vol_pct,
)


class Config(BaseModel):
    """Regime classification (trend vs chop) from 15m + 1h candles."""
    connector_name: str = Field(default="hyperliquid_perpetual", description="Exchange connector")
    trading_pair: str = Field(default="BTC-USD", description="Trading pair")
    mom_short_bars_15m: int = Field(default=8, description="Short momentum lookback in 15m bars (8 = 2h)")
    mom_long_bars_1h: int = Field(default=12, description="Long momentum lookback in 1h bars (12 = 12h)")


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


def _fmt(v, spec=".2f", suffix=""):
    return f"{v:{spec}}{suffix}" if v is not None else "n/a"


async def run(config: Config, context: ContextTypes.DEFAULT_TYPE) -> str:
    client = await get_client(context._chat_id, context=context)
    if not client:
        return "No server available"

    # hummingbot-api keys candle feeds by (connector, pair, interval) and the
    # CREATING request's max_records permanently caps the feed buffer. The
    # target_trend core routine shares these 15m/1h feeds and needs ~650 bars
    # for its ATR(200)+SMA(200) warmup, so request the larger capacity here
    # and slice back down — regime math stays on its original window.
    FEED_CAPACITY = 650

    async def fetch(interval: str, max_records: int) -> list[dict]:
        try:
            resp = await client.market_data.get_candles(
                connector_name=config.connector_name,
                trading_pair=config.trading_pair,
                interval=interval,
                max_records=FEED_CAPACITY,
            )
            return _normalize_candles(resp)[-max_records:]
        except Exception:
            return []

    c15 = await fetch("15m", 100)
    c1h = await fetch("1h", 100)
    if not c15:
        return "REGIME: CHOP (confidence 0.00)\nError: no 15m candle data — defaulting to no-trade."

    h15 = [c["h"] for c in c15]
    l15 = [c["l"] for c in c15]
    cl15 = [c["c"] for c in c15]
    cl1h = [c["c"] for c in c1h]

    adx_15 = adx(h15, l15, cl15, 14)
    chop_15 = choppiness(h15, l15, cl15, 14)
    atr_15 = atr(h15, l15, cl15, 14)
    atr_pct = atr_15 / cl15[-1] * 100 if atr_15 is not None and cl15[-1] else None
    mom_short = momentum_pct(cl15, config.mom_short_bars_15m)
    mom_long = momentum_pct(cl1h, config.mom_long_bars_1h) if cl1h else None
    rv_15 = realized_vol_pct(cl15)

    # Bollinger bandwidth percentile: where does current squeeze/expansion
    # sit vs the rolling history of this window?
    bw_now = bollinger_bandwidth(cl15, 20)
    bw_history = [
        bw for i in range(20, len(cl15) + 1)
        if (bw := bollinger_bandwidth(cl15[:i], 20)) is not None
    ]
    bw_pctile = percentile_rank(bw_history, bw_now) if bw_now is not None else None

    verdict, confidence = classify_regime(
        adx_value=adx_15,
        chop_value=chop_15,
        mom_short_pct=mom_short,
        mom_long_pct=mom_long,
        atr_pct=atr_pct,
    )

    lines = [
        f"REGIME: {verdict} (confidence {confidence:.2f})",
        "",
        f"## {config.trading_pair} on {config.connector_name} — regime metrics",
        f"adx_14_15m: {_fmt(adx_15)}  (>= 25 trend, < 20 chop)",
        f"choppiness_14_15m: {_fmt(chop_15)}  (>= 61.8 chop, <= 50 trend)",
        f"atr_pct_15m: {_fmt(atr_pct, '.3f', '%')}",
        f"momentum_short ({config.mom_short_bars_15m}x15m = {config.mom_short_bars_15m * 15 // 60}h): {_fmt(mom_short, '+.3f', '%')}",
        f"momentum_long ({config.mom_long_bars_1h}x1h): {_fmt(mom_long, '+.3f', '%')}",
        f"realized_vol_15m: {_fmt(rv_15, '.3f', '%')} per bar",
        f"bollinger_bandwidth_15m: {_fmt(bw_now, '.5f')}  percentile: {_fmt(bw_pctile, '.0f')}",
        f"last_close: {cl15[-1]:.2f}  bars_15m: {len(c15)}  bars_1h: {len(c1h)}",
        "",
        "Interpretation: trade ONLY on TRENDING_UP or TRENDING_DOWN. "
        "CHOP or VOLATILE_NO_TREND or missing data = stay FLAT.",
    ]
    return "\n".join(lines)
