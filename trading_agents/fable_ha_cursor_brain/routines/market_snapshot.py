"""Fast per-tick market snapshot for the Fable HA BTC perp brain.

Pulls every fast signal Hummingbot exposes for Hyperliquid BTC perps:
1m + 5m candles, order book (spread / imbalance / slippage for our
notional), funding info, and computed indicators.

Heikin Ashi mode (candle_type="heikin_ashi"): RSI is computed on HA
closes (smoothed, dampened extremes); EMA, ATR, VWAP, volume aggression,
prices, and micro-structure stay on RAW candles. Output labels every
HA-derived value so the agent can reason about the split.
"""

from pydantic import BaseModel, Field
from telegram.ext import ContextTypes

from config_manager import get_client
from condor.trading_agent.indicators import (
    atr,
    book_imbalance,
    ema,
    heikin_ashi,
    momentum_pct,
    rsi,
    volume_aggression,
    vwap,
)


# Fetch size for ALL candle requests: hummingbot-api sizes a shared feed by the
# FIRST request's max_records for a (connector, pair, interval); core routines
# run concurrently, so a small request here can permanently cap the feed below
# Target Trend's ~400-bar warm-up (the 15M_FEED_DARK incident). Fetch big,
# slice locally — display windows keep downstream numbers byte-identical.
_FETCH_RECORDS = 650
_DISPLAY_BARS = {"1m": 60, "5m": 48, "15m": 64}


class Config(BaseModel):
    """Per-tick market snapshot: price, candles, book, slippage, funding, indicators."""
    connector_name: str = Field(default="hyperliquid_perpetual", description="Exchange connector")
    trading_pair: str = Field(default="BTC-USD", description="Trading pair")
    notional_quote: float = Field(default=30000.0, description="Trade notional in quote for slippage estimate")
    summary_bars: int = Field(default=10, description="Bars per interval to summarize in the micro-structure line")
    raw_bars: int = Field(default=4, description="Raw candle rows to print per interval")
    book_depth: int = Field(default=10, description="Order book levels per side")
    candle_type: str = Field(
        default="standard",
        description='"standard" or "heikin_ashi" (HA: RSI on HA closes; EMA/ATR/VWAP stay raw)',
    )


def _try_get(d, *keys, default=None):
    if not isinstance(d, dict):
        return default
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def _normalize_candles(raw) -> list[dict]:
    """Normalize candle records (dicts or arrays) to {ts,o,h,l,c,v}."""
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


async def _fetch_candles(client, config: Config, interval: str, max_records: int) -> list[dict]:
    try:
        resp = await client.market_data.get_candles(
            connector_name=config.connector_name,
            trading_pair=config.trading_pair,
            interval=interval,
            max_records=max_records,
        )
        return _normalize_candles(resp)
    except Exception:
        return []


def _interval_indicators(candles: list[dict], label: str, candle_type: str = "standard") -> list[str]:
    """Indicator block for one candle interval.

    With candle_type="heikin_ashi", RSI is computed on HA closes and labeled
    rsi_14_HA; EMA/ATR/VWAP/volume_aggression remain on raw candles.
    """
    closes = [c["c"] for c in candles]
    highs = [c["h"] for c in candles]
    lows = [c["l"] for c in candles]
    opens = [c["o"] for c in candles]
    vols = [c["v"] for c in candles]

    use_ha = candle_type == "heikin_ashi"
    header = f"### {label} indicators ({len(candles)} bars)"
    if use_ha:
        header += " [RSI on Heikin Ashi; EMA/ATR/VWAP on raw]"
    lines = [header]
    if len(closes) < 2:
        lines.append("insufficient candle data")
        return lines

    last = closes[-1]
    if use_ha:
        _, _, _, ha_closes = heikin_ashi(opens, highs, lows, closes)
        r = rsi(ha_closes, 14)
        rsi_label = "rsi_14_HA"
    else:
        r = rsi(closes, 14)
        rsi_label = "rsi_14"
    e9, e21 = ema(closes, 9), ema(closes, 21)
    a = atr(highs, lows, closes, 14)
    vw = vwap(highs, lows, closes, vols)
    aggr = volume_aggression(opens, closes, vols)

    lines.append(f"{rsi_label}: {r:.2f}" if r is not None else f"{rsi_label}: n/a")
    if e9 is not None and e21 is not None:
        cross = "BULLISH (9>21)" if e9 > e21 else "BEARISH (9<21)" if e9 < e21 else "FLAT"
        lines.append(f"ema_9: {e9:.2f}  ema_21: {e21:.2f}  cross: {cross}")
    if a is not None and last:
        lines.append(f"atr_14: {a:.2f}  atr_pct: {a / last * 100:.3f}%")
    if vw is not None and last:
        lines.append(f"vwap: {vw:.2f}  price_vs_vwap: {(last / vw - 1) * 100:+.3f}%")
    if aggr is not None:
        side = "buyers dominant" if aggr > 0.55 else "sellers dominant" if aggr < 0.45 else "balanced"
        lines.append(f"volume_aggression: {aggr:.2f} ({side}; share of volume on up-close bars)")
    return lines


def _candle_section(candles: list[dict], label: str, summary_bars: int, raw_bars: int) -> list[str]:
    """Compact micro-structure read: one summary line + the last few raw bars.

    Replaces the old verbose N-row candle dump — indicator blocks already carry
    trend/momentum/vol, so this keeps just a dense price-action shape.
    """
    if not candles:
        return [f"### {label} candles: n/a"]

    window = candles[-summary_bars:]
    highs = [c["h"] for c in window]
    lows = [c["l"] for c in window]
    hi, lo = max(highs), min(lows)
    rng_pct = (hi - lo) / lo * 100.0 if lo else 0.0
    up = sum(1 for c in window if c["c"] > c["o"])
    dn = sum(1 for c in window if c["c"] < c["o"])
    net_pct = (window[-1]["c"] / window[0]["o"] - 1.0) * 100.0 if window[0]["o"] else 0.0

    def _body(c) -> str:
        return "+" if c["c"] > c["o"] else "-" if c["c"] < c["o"] else "0"

    last3 = ",".join(_body(c) for c in window[-3:])

    vol = [c["v"] for c in window]
    if len(vol) >= 4:
        half = len(vol) // 2
        first_avg = sum(vol[:half]) / max(half, 1)
        last_avg = sum(vol[half:]) / max(len(vol) - half, 1)
        vol_trend = "rising" if last_avg > first_avg * 1.1 else "falling" if last_avg < first_avg * 0.9 else "flat"
    else:
        vol_trend = "n/a"

    lines = [
        f"recent {len(window)}×{label}: range {lo:.1f}-{hi:.1f} ({rng_pct:.2f}%) | "
        f"{up} up / {dn} dn | last3 bodies {last3} | net {net_pct:+.2f}% | vol {vol_trend}"
    ]
    tail = candles[-raw_bars:]
    lines.append(f"### Last {len(tail)} × {label} candles (ts | o h l c | v)")
    for c in tail:
        lines.append(f"{c['ts']} | {c['o']:.2f} {c['h']:.2f} {c['l']:.2f} {c['c']:.2f} | v={c['v']:.4f}")
    return lines


async def run(config: Config, context: ContextTypes.DEFAULT_TYPE) -> str:
    client = await get_client(context._chat_id, context=context)
    if not client:
        return "No server available"

    lines = [f"## {config.trading_pair} on {config.connector_name} — market snapshot"]
    if config.candle_type == "heikin_ashi":
        lines.append(
            "candles: HEIKIN ASHI mode — rsi_14_HA is smoothed (dampened extremes, "
            "fewer overbought/oversold prints); EMA/ATR/VWAP/prices/book are RAW market values."
        )

    # --- Candles (1m + 5m + 15m) ---
    candles_1m = (await _fetch_candles(client, config, "1m", _FETCH_RECORDS))[-_DISPLAY_BARS["1m"]:]
    candles_5m = (await _fetch_candles(client, config, "5m", _FETCH_RECORDS))[-_DISPLAY_BARS["5m"]:]
    candles_15m = (await _fetch_candles(client, config, "15m", _FETCH_RECORDS))[-_DISPLAY_BARS["15m"]:]
    if not candles_1m:
        return "Error: no 1m candle data available"

    closes_1m = [c["c"] for c in candles_1m]
    last_close = closes_1m[-1]
    lines.append(f"last_close: {last_close:.2f}")
    for bars, label in ((5, "5m"), (15, "15m"), (30, "30m")):
        m = momentum_pct(closes_1m, bars)
        if m is not None:
            lines.append(f"momentum_{label}: {m:+.3f}%")

    # --- Order book ---
    try:
        ob = await client.market_data.get_order_book(
            connector_name=config.connector_name,
            trading_pair=config.trading_pair,
            depth=config.book_depth,
        )
        bids = ob.get("bids") or ob.get("bid") or []
        asks = ob.get("asks") or ob.get("ask") or []

        def _row(r):
            if isinstance(r, (list, tuple)) and len(r) >= 2:
                return float(r[0]), float(r[1])
            if isinstance(r, dict):
                return (float(_try_get(r, "price", "p", default=0)),
                        float(_try_get(r, "amount", "size", "q", default=0)))
            return 0.0, 0.0

        bid_rows = [_row(b) for b in bids[:config.book_depth]]
        ask_rows = [_row(a) for a in asks[:config.book_depth]]
        lines.append("")
        lines.append("### Order book")
        if bid_rows and ask_rows:
            top_bid, top_ask = bid_rows[0][0], ask_rows[0][0]
            mid = (top_bid + top_ask) / 2
            spread_bps = (top_ask - top_bid) / mid * 10000 if mid else 0.0
            imb = book_imbalance(sum(r[1] for r in bid_rows), sum(r[1] for r in ask_rows))
            lines.append(f"top_bid: {top_bid:.2f}  top_ask: {top_ask:.2f}  spread_bps: {spread_bps:.2f}")
            lines.append(f"book_imbalance_top{config.book_depth}: {imb:+.3f}")

            # Slippage estimate for our notional (market order both ways)
            base_volume = config.notional_quote / mid if mid else 0.0
            for is_buy, side in ((True, "buy"), (False, "sell")):
                try:
                    vw_resp = await client.market_data.get_vwap_for_volume(
                        connector_name=config.connector_name,
                        trading_pair=config.trading_pair,
                        volume=base_volume,
                        is_buy=is_buy,
                    )
                    vwap_px = _try_get(vw_resp, "result_price", "average_price", "vwap", "price", "result")
                    if vwap_px:
                        vwap_px = float(vwap_px)
                        slip_bps = abs(vwap_px - mid) / mid * 10000
                        lines.append(
                            f"slippage_{side}_{config.notional_quote:.0f}q: "
                            f"vwap={vwap_px:.2f} ({slip_bps:.2f} bps from mid)"
                        )
                except Exception as e:
                    lines.append(f"slippage_{side}: error {str(e)[:80]}")
        else:
            lines.append("order book empty")
    except Exception as e:
        lines.append(f"order_book_error: {str(e)[:120]}")

    # --- Funding ---
    lines.append("")
    lines.append("### Funding")
    try:
        f = await client.market_data.get_funding_info(
            connector_name=config.connector_name,
            trading_pair=config.trading_pair,
        )
        rate = _try_get(f, "rate", "funding_rate", "fundingRate")
        mark = _try_get(f, "mark_price", "markPrice", "mark")
        index = _try_get(f, "index_price", "indexPrice", "index")
        next_ts = _try_get(f, "next_funding_utc_timestamp", "next_funding_time", "nextFundingTime")
        if rate is not None:
            rate = float(rate)
            # Hyperliquid funding is hourly: 24*365 periods/year
            lines.append(f"funding_rate: {rate:+.6f} ({rate * 24 * 365 * 100:+.2f}% annualized, hourly funding)")
        if mark is not None and index is not None:
            mark, index = float(mark), float(index)
            basis_bps = (mark - index) / index * 10000 if index else 0.0
            lines.append(f"mark: {mark:.2f}  index: {index:.2f}  basis_bps: {basis_bps:+.2f}")
        if next_ts is not None:
            import time
            mins = (float(next_ts) - time.time()) / 60
            lines.append(f"next_funding_in_min: {mins:.1f}")
        if rate is None and mark is None:
            lines.append(f"funding raw: {str(f)[:200]}")
    except Exception as e:
        lines.append(f"funding_error: {str(e)[:120]}")

    # --- Indicators per interval (1m + 5m + 15m) ---
    lines.append("")
    lines.extend(_interval_indicators(candles_1m, "1m", config.candle_type))
    if candles_5m:
        lines.append("")
        lines.extend(_interval_indicators(candles_5m, "5m", config.candle_type))
    if candles_15m:
        lines.append("")
        lines.extend(_interval_indicators(candles_15m, "15m", config.candle_type))

    # --- Compact candle micro-structure (1m + 5m + 15m) ---
    for candles, label in ((candles_1m, "1m"), (candles_5m, "5m"), (candles_15m, "15m")):
        if candles:
            lines.append("")
            lines.extend(_candle_section(candles, label, config.summary_bars, config.raw_bars))

    return "\n".join(lines)
