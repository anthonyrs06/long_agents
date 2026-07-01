"""Local flip-only TT backtest simulator (supports Heikin Ashi signals).

Execution semantics mirror the hummingbot-api target_trend_v1 controller:
enter on flip at the signal bar's RAW close, exit on take-profit (intrabar,
raw high/low), optional stop-loss (checked before TP when both hit — the
conservative assumption), or on the opposite flip at that bar's raw close.
"""

from condor.tt_local_backtest import simulate_trades


def _bar(ts, o, h, l, c):
    return {"ts": ts, "o": o, "h": h, "l": l, "c": c}


def test_no_signals_no_trades():
    candles = [_bar(i, 100, 101, 99, 100) for i in range(5)]
    r = simulate_trades(candles, [], tp_price=0.01, sl_price=None, trade_cost=0.0)
    assert r["trades"] == []
    assert r["net_pnl_pct"] == 0.0


def test_long_hits_take_profit_intrabar():
    # BUY at bar 1 close=100; TP 1% -> 101; bar 3 high=102 hits it.
    candles = [
        _bar(0, 100, 100, 100, 100),
        _bar(1, 100, 100, 100, 100),
        _bar(2, 100, 100.5, 99.8, 100.2),
        _bar(3, 100.2, 102, 100, 101.5),
    ]
    signals = [{"index": 1, "type": "buy"}]
    r = simulate_trades(candles, signals, tp_price=0.01, sl_price=None, trade_cost=0.0)
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert t["side"] == "long"
    assert t["entry"] == 100
    assert t["exit"] == 101.0  # exact TP fill
    assert t["reason"] == "tp"
    assert abs(t["ret_pct"] - 0.01) < 1e-9
    assert r["wins"] == 1


def test_short_stopped_out_before_tp_when_both_hit():
    # SELL at bar 0 close=100, TP 1% -> 99, SL 1% -> 101; bar 1 spans both.
    candles = [
        _bar(0, 100, 100, 100, 100),
        _bar(1, 100, 101.5, 98.5, 99.0),
    ]
    signals = [{"index": 0, "type": "sell"}]
    r = simulate_trades(candles, signals, tp_price=0.01, sl_price=0.01, trade_cost=0.0)
    t = r["trades"][0]
    assert t["side"] == "short"
    assert t["reason"] == "sl"  # conservative: SL first when both barriers hit
    assert abs(t["ret_pct"] + 0.01) < 1e-9
    assert r["wins"] == 0


def test_exit_on_opposite_flip_at_raw_close():
    # BUY at bar 0 close=100; no barriers reached; SELL flip at bar 2 close=100.5
    # closes the long AND opens a short, which then runs to the end (marked open).
    candles = [
        _bar(0, 100, 100.2, 99.8, 100),
        _bar(1, 100, 100.4, 99.9, 100.3),
        _bar(2, 100.3, 100.6, 100.1, 100.5),
        _bar(3, 100.5, 100.7, 100.2, 100.4),
    ]
    signals = [{"index": 0, "type": "buy"}, {"index": 2, "type": "sell"}]
    r = simulate_trades(candles, signals, tp_price=0.10, sl_price=None, trade_cost=0.0)
    assert len(r["trades"]) == 2
    long_t, short_t = r["trades"]
    assert long_t["reason"] == "flip"
    assert long_t["exit"] == 100.5
    assert abs(long_t["ret_pct"] - 0.005) < 1e-9
    assert short_t["side"] == "short"
    assert short_t["reason"] == "open"  # still open at end of data


def test_trade_cost_subtracted_per_round_trip():
    candles = [
        _bar(0, 100, 100, 100, 100),
        _bar(1, 100, 102, 100, 101.5),
    ]
    signals = [{"index": 0, "type": "buy"}]
    r = simulate_trades(candles, signals, tp_price=0.01, sl_price=None, trade_cost=0.001)
    t = r["trades"][0]
    # 1% gross - 2 * 0.1% cost = 0.8% net
    assert abs(t["ret_pct"] - 0.008) < 1e-9
