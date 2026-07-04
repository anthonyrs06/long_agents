from pydantic import BaseModel, Field
from telegram.ext import ContextTypes
from config_manager import get_client


class Config(BaseModel):
    """Fetch 1m candles, order book snapshot, and RSI(14) for the AI scalper."""
    connector_name: str = Field(default="hyperliquid_perpetual", description="Exchange connector")
    trading_pair: str = Field(default="BTC-USD", description="Trading pair")
    interval: str = Field(default="1m", description="Candle interval")
    bars: int = Field(default=30, description="Number of candle bars to return")
    rsi_period: int = Field(default=14, description="RSI period")
    book_depth: int = Field(default=10, description="Order book levels to show per side")


def _compute_rsi(closes: list[float], period: int) -> float | None:
    if len(closes) < period + 1:
        return None
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gain = max(diff, 0.0)
        loss = max(-diff, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _try_get(d, *keys, default=None):
    if not isinstance(d, dict):
        return default
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


async def run(config: Config, context: ContextTypes.DEFAULT_TYPE) -> str:
    client = await get_client(context._chat_id, context=context)
    if not client:
        return "No server available"

    # Candles — try multiple call signatures.
    # Request _FETCH_RECORDS so the shared hummingbot-api feed is never capped
    # below other consumers' needs (feeds are sized by the FIRST request);
    # the legacy window is re-applied after normalization so downstream
    # numbers are unchanged.
    _FETCH_RECORDS = 650
    legacy_window = max(config.bars, config.rsi_period + 1) + 5
    candles = None
    candles_err = None
    for kwargs in (
        {"connector_name": config.connector_name, "trading_pair": config.trading_pair, "interval": config.interval, "max_records": _FETCH_RECORDS},
        {"connector_name": config.connector_name, "trading_pair": config.trading_pair, "interval": config.interval},
    ):
        try:
            resp = await client.market_data.get_candles(**kwargs)
            if isinstance(resp, dict):
                candles = resp.get("data") or resp.get("candles") or resp.get("result")
            else:
                candles = resp
            if candles:
                break
        except Exception as e:
            candles_err = str(e)
            continue

    if not candles:
        return f"Error fetching candles: {candles_err or 'no data'}"

    # Normalize candle records to dicts with o/h/l/c/v/ts
    norm = []
    for c in candles:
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
                "ts": c[0],
                "o": float(c[1]),
                "h": float(c[2]),
                "l": float(c[3]),
                "c": float(c[4]),
                "v": float(c[5]),
            })
    if not norm:
        return f"Candle data not in recognized format. Raw sample: {str(candles[:1])[:300]}"

    norm = norm[-legacy_window:]
    closes = [c["c"] for c in norm]
    rsi = _compute_rsi(closes, config.rsi_period)

    last_bars = norm[-config.bars:]
    last_close = closes[-1]
    first_close = closes[-config.bars] if len(closes) >= config.bars else closes[0]
    pct_change = ((last_close - first_close) / first_close * 100) if first_close else 0.0

    # Order book
    bids = []
    asks = []
    ob_err = None
    try:
        ob_resp = await client.market_data.get_order_book(
            connector_name=config.connector_name,
            trading_pair=config.trading_pair,
        )
        if isinstance(ob_resp, dict):
            bids = ob_resp.get("bids") or ob_resp.get("bid") or []
            asks = ob_resp.get("asks") or ob_resp.get("ask") or []
    except Exception as e:
        ob_err = str(e)

    def _row(r):
        if isinstance(r, (list, tuple)) and len(r) >= 2:
            return float(r[0]), float(r[1])
        if isinstance(r, dict):
            return float(_try_get(r, "price", "p", default=0)), float(_try_get(r, "amount", "size", "q", default=0))
        return 0.0, 0.0

    bid_rows = [_row(b) for b in bids[: config.book_depth]]
    ask_rows = [_row(a) for a in asks[: config.book_depth]]
    top_bid = bid_rows[0][0] if bid_rows else None
    top_ask = ask_rows[0][0] if ask_rows else None
    spread_bps = None
    if top_bid and top_ask:
        mid = (top_bid + top_ask) / 2
        spread_bps = (top_ask - top_bid) / mid * 10000

    bid_vol = sum(r[1] for r in bid_rows)
    ask_vol = sum(r[1] for r in ask_rows)
    imbalance = None
    if (bid_vol + ask_vol) > 0:
        imbalance = (bid_vol - ask_vol) / (bid_vol + ask_vol)

    lines = []
    lines.append(f"## {config.trading_pair} on {config.connector_name}")
    lines.append(f"last_close: {last_close:.2f}")
    lines.append(f"pct_change_{config.bars}m: {pct_change:+.3f}%")
    lines.append(f"rsi_{config.rsi_period}: {rsi:.2f}" if rsi is not None else "rsi: n/a")
    if top_bid and top_ask:
        lines.append(f"top_bid: {top_bid:.2f}  top_ask: {top_ask:.2f}  spread_bps: {spread_bps:.2f}")
    if imbalance is not None:
        lines.append(f"book_imbalance_top{config.book_depth}: {imbalance:+.3f}  (bid_vol={bid_vol:.4f} ask_vol={ask_vol:.4f})")
    if ob_err:
        lines.append(f"order_book_error: {ob_err}")

    lines.append("")
    lines.append(f"### Last {len(last_bars)} × {config.interval} candles (o/h/l/c/v)")
    for c in last_bars:
        lines.append(f"{c['ts']} | {c['o']:.2f} {c['h']:.2f} {c['l']:.2f} {c['c']:.2f} | v={c['v']:.4f}")

    return "\n".join(lines)
