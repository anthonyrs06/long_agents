"""Position health check for the Composer BTC perp brain.

Reports the open position (if any): unrealized PnL as % of margin,
distance to TP / SL / approximate liquidation, and funding paid.
"""

from pydantic import BaseModel, Field
from telegram.ext import ContextTypes

from config_manager import get_client


class Config(BaseModel):
    """Open position health: PnL on margin, TP/SL/liquidation distance, funding paid."""
    connector_name: str = Field(default="hyperliquid_perpetual", description="Exchange connector")
    trading_pair: str = Field(default="BTC-USD", description="Trading pair")
    leverage: int = Field(default=30, description="Position leverage (for margin math)")
    take_profit_pct: float = Field(default=0.00333, description="TP as price fraction (0.00333 = 0.333%)")
    stop_loss_pct: float = Field(default=0.005, description="SL as price fraction (0.005 = 0.5%)")


def _try_get(d, *keys, default=None):
    if not isinstance(d, dict):
        return default
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def _to_float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


async def run(config: Config, context: ContextTypes.DEFAULT_TYPE) -> str:
    client = await get_client(context._chat_id, context=context)
    if not client:
        return "No server available"

    lines = [f"## {config.trading_pair} on {config.connector_name} — position health"]

    # --- Find the open position for our pair ---
    position = None
    try:
        resp = await client.trading.get_positions(
            connector_names=[config.connector_name], limit=50,
        )
        rows = resp.get("data") or resp.get("positions") or resp.get("result") or []
        for p in rows:
            pair = _try_get(p, "trading_pair", "tradingPair", "symbol", "pair", default="")
            amount = _to_float(_try_get(p, "amount", "size", "position_amount", "quantity"), 0.0)
            if pair == config.trading_pair and amount:
                position = p
                break
    except Exception as e:
        return f"position_fetch_error: {str(e)[:160]}"

    if position is None:
        lines.append("No open position. State: FLAT.")
        return "\n".join(lines)

    amount = _to_float(_try_get(position, "amount", "size", "position_amount", "quantity"), 0.0)
    entry = _to_float(_try_get(position, "entry_price", "entryPrice", "average_price", "avg_price"))
    upnl = _to_float(_try_get(position, "unrealized_pnl", "unrealizedPnl", "unrealized_profit", "pnl"))
    raw_side = str(_try_get(position, "side", "position_side", "positionSide", default="")).upper()
    if raw_side in ("LONG", "BUY", "1"):
        side = "LONG"
    elif raw_side in ("SHORT", "SELL", "2"):
        side = "SHORT"
    else:
        side = "LONG" if (amount or 0) > 0 else "SHORT"
    abs_amount = abs(amount or 0.0)

    # --- Current price ---
    current = None
    try:
        prices = await client.market_data.get_prices(config.connector_name, config.trading_pair)
        price_map = prices.get("prices") if isinstance(prices, dict) else None
        if isinstance(price_map, dict):
            current = _to_float(price_map.get(config.trading_pair))
        if current is None and isinstance(prices, dict):
            current = _to_float(prices.get(config.trading_pair))
    except Exception:
        pass

    lines.append(f"side: {side}  amount: {abs_amount:.6f}  entry_price: {entry:.2f}" if entry
                 else f"side: {side}  amount: {abs_amount:.6f}  entry_price: n/a")

    notional = abs_amount * (current or entry or 0.0)
    margin = notional / config.leverage if config.leverage else None
    if notional:
        lines.append(f"notional: {notional:.2f}  margin_at_{config.leverage}x: {margin:.2f}")

    if upnl is not None and margin:
        lines.append(f"unrealized_pnl: {upnl:+.2f} ({upnl / margin * 100:+.2f}% of margin)")
    elif upnl is not None:
        lines.append(f"unrealized_pnl: {upnl:+.2f}")

    if entry and current:
        move = (current / entry - 1.0) * 100.0
        signed_move = move if side == "LONG" else -move
        lines.append(f"current_price: {current:.2f}  price_move_from_entry: {move:+.3f}% "
                     f"(favorable: {signed_move:+.3f}%)")

        sign = 1 if side == "LONG" else -1
        tp_price = entry * (1 + sign * config.take_profit_pct)
        sl_price = entry * (1 - sign * config.stop_loss_pct)
        # Approximate liquidation: full margin loss, less a maintenance buffer.
        liq_move = (1.0 / config.leverage) * 0.97 * 100.0
        liq_price = entry * (1 - sign * liq_move / 100.0)
        lines.append(f"tp_price: {tp_price:.2f} ({abs(tp_price - current) / current * 100:.3f}% away)")
        lines.append(f"sl_price: {sl_price:.2f} ({abs(sl_price - current) / current * 100:.3f}% away)")
        lines.append(f"approx_liq_price: {liq_price:.2f} (~{liq_move:.2f}% adverse from entry; approximate)")

    # --- Funding paid on this pair ---
    try:
        fp = await client.trading.get_funding_payments(
            connector_names=[config.connector_name],
            trading_pair=config.trading_pair,
            limit=50,
        )
        rows = fp.get("data") or fp.get("payments") or fp.get("result") or []
        total = 0.0
        count = 0
        for r in rows:
            amt = _to_float(_try_get(r, "amount", "funding_payment", "payment"), None)
            if amt is not None:
                total += amt
                count += 1
        if count:
            lines.append(f"funding_payments (last {count}): {total:+.4f} total")
    except Exception as e:
        lines.append(f"funding_payments_error: {str(e)[:120]}")

    return "\n".join(lines)
