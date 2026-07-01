"""Local flip-only Target Trend backtest simulator.

Runs entirely in-process on historical candles so signal candles can be
transformed (e.g. Heikin Ashi) before TT is computed — something the
hummingbot-api backtest engine cannot do. Execution always happens at RAW
prices: HA affects only which bars produce flip signals.

Semantics mirror the target_trend_v1 controller: enter on a flip at that
bar's raw close, exit intrabar on take-profit / optional stop-loss (SL is
checked first when both barriers are hit in the same bar — conservative),
or on the opposite flip at that bar's raw close (which also opens the
reverse position). The final position, if still open, is reported with
reason "open" and marked-to-market at the last close.
"""

from __future__ import annotations

from typing import Any

__all__ = ["simulate_trades", "run_tt_backtest"]


def simulate_trades(
    candles: list[dict],
    signals: list[dict],
    *,
    tp_price: float,
    sl_price: float | None,
    trade_cost: float = 0.0,
) -> dict[str, Any]:
    """Simulate flip-only entries over raw candles.

    Args:
        candles: raw bars, oldest first, each {ts, o, h, l, c}.
        signals: [{"index": bar index, "type": "buy"|"sell"}, ...] — indexes
            refer to positions in ``candles`` (signal bars, possibly computed
            on a transformed series of the same length).
        tp_price: take-profit as a price fraction (e.g. 0.02 = 2% move).
        sl_price: optional stop-loss price fraction.
        trade_cost: per-side cost fraction (subtracted twice per round trip).

    Returns:
        {"trades": [...], "net_pnl_pct", "wins", "losses"} where each trade is
        {"side", "entry_index", "exit_index", "entry", "exit", "ret_pct", "reason"}.
    """
    sig_by_index = {int(s["index"]): s["type"] for s in signals}
    trades: list[dict] = []
    side: str | None = None
    entry_px = 0.0
    entry_i = 0

    def _close_trade(exit_i: int, exit_px: float, reason: str) -> None:
        nonlocal side
        gross = (exit_px / entry_px - 1.0) if side == "long" else (1.0 - exit_px / entry_px)
        trades.append({
            "side": side,
            "entry_index": entry_i,
            "exit_index": exit_i,
            "entry": entry_px,
            "exit": exit_px,
            "ret_pct": gross - 2 * trade_cost,
            "reason": reason,
        })
        side = None

    for i, bar in enumerate(candles):
        if side is not None:
            hi, lo = float(bar["h"]), float(bar["l"])
            if side == "long":
                tp_level = entry_px * (1.0 + tp_price)
                sl_level = entry_px * (1.0 - sl_price) if sl_price is not None else None
                # Conservative: when a bar spans both barriers, assume SL filled first.
                if sl_level is not None and lo <= sl_level:
                    _close_trade(i, sl_level, "sl")
                elif hi >= tp_level:
                    _close_trade(i, tp_level, "tp")
            else:
                tp_level = entry_px * (1.0 - tp_price)
                sl_level = entry_px * (1.0 + sl_price) if sl_price is not None else None
                if sl_level is not None and hi >= sl_level:
                    _close_trade(i, sl_level, "sl")
                elif lo <= tp_level:
                    _close_trade(i, tp_level, "tp")

        sig = sig_by_index.get(i)
        if sig:
            want = "long" if sig == "buy" else "short"
            close_px = float(bar["c"])
            if side is not None and side != want:
                _close_trade(i, close_px, "flip")
            if side is None:
                side = want
                entry_px = close_px
                entry_i = i

    if side is not None and candles:
        _close_trade(len(candles) - 1, float(candles[-1]["c"]), "open")

    closed = [t for t in trades if t["reason"] != "open"]
    wins = sum(1 for t in closed if t["ret_pct"] > 0)
    return {
        "trades": trades,
        "net_pnl_pct": sum(t["ret_pct"] for t in trades),
        "wins": wins,
        "losses": len(closed) - wins,
    }


def run_tt_backtest(
    raw_candles: list[dict],
    *,
    length: int = 10,
    candle_type: str = "standard",
    tp_price: float,
    sl_price: float | None,
    trade_cost: float = 0.0,
    min_signal_index: int = 0,
) -> dict[str, Any] | None:
    """Compute TT flips on (optionally HA-transformed) candles, execute on raw.

    ``raw_candles``: oldest-first bars {ts, o, h, l, c}. Returns None when the
    series is too short for the TT warm-up. ``min_signal_index`` drops flip
    signals before that bar — used to exclude the indicator warm-up prefix
    from trading while still letting TT converge on it.
    """
    from condor.trading_agent.indicators import heikin_ashi, target_trend_series

    signal_candles = raw_candles
    if candle_type == "heikin_ashi":
        ha_o, ha_h, ha_l, ha_c = heikin_ashi(
            [c["o"] for c in raw_candles],
            [c["h"] for c in raw_candles],
            [c["l"] for c in raw_candles],
            [c["c"] for c in raw_candles],
        )
        signal_candles = [
            {**c, "o": ha_o[i], "h": ha_h[i], "l": ha_l[i], "c": ha_c[i]}
            for i, c in enumerate(raw_candles)
        ]

    series = target_trend_series(
        [c["h"] for c in signal_candles],
        [c["l"] for c in signal_candles],
        [c["c"] for c in signal_candles],
        length=length,
    )
    if series is None:
        return None

    signals = [s for s in series["signals"] if int(s["index"]) >= min_signal_index]
    result = simulate_trades(
        raw_candles,
        signals,
        tp_price=tp_price,
        sl_price=sl_price,
        trade_cost=trade_cost,
    )
    result["signal_count"] = len(signals)
    result["candle_type"] = candle_type
    return result
