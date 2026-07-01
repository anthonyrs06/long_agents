#!/usr/bin/env python3
"""Parameter sweep: scalp the BTC wiggle WITHIN the Target Trend direction.

Backtests the existing `rsi_v1` controller configured as a TT-direction-filtered
mean-reversion scalper:
  - Target Trend (state mode) = directional regime filter (long only in bullish TT,
    short only in bearish TT),
  - RSI oversold/overbought = pullback entry timing within that regime,
  - small fixed take-profit + stop-loss bracket = the "scalp the wiggle" exit.

It sweeps take_profit x stop_loss x RSI thresholds (x interval) and ranks configs
by net-of-fee PnL, win rate, trade frequency, and drawdown so we can find a config
where repeated wiggle-scalping is positive after costs.

Engine notes:
  - hyperliquid_perpetual is unsupported by the backtest engine; okx_perpetual
    BTC-USDT is the proxy (live trading stays on Hyperliquid BTC-USD).
  - take_profit / stop_loss are PRICE fractions (rsi_v1 / DirectionalTrading base).
    At 30x leverage, margin ROI = price_fraction * leverage (0.00333 price = +10%).
  - Runs are SEQUENTIAL on purpose: the backtesting service shares one engine
    instance, so concurrent tasks contaminate each other's results.

Read-only against the engine (POST tasks + poll). Does not touch the Opus brain,
the TT chart overlay, or any saved bot config.

Examples:
    # coarse sweep, 5m, last 30 days
    python scripts/sweep_tt_scalp.py --interval 5m --days 30 \
        --tp-grid 0.0025,0.00333,0.005 --sl-grid 0.004,0.005,0.00667 \
        --rsi-grid 20/80,25/75

    # cost-stress a single finalist (grid of one), elevated fee for mark-slippage
    python scripts/sweep_tt_scalp.py --interval 5m --days 30 \
        --tp-grid 0.00333 --sl-grid 0.005 --rsi-grid 25/75 --trade-cost 0.0012
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

from condor.backtest_intervals import validate_backtest_intervals


def _headers(auth: str) -> dict:
    token = base64.b64encode(auth.encode()).decode()
    return {"Authorization": f"Basic {token}", "Content-Type": "application/json"}


def _build_config(args, interval, tp, sl, rsi_long, rsi_short) -> dict:
    return {
        "id": "",
        "controller_name": "rsi_v1",
        "controller_type": "directional_trading",
        "connector_name": args.connector,
        "trading_pair": args.pair,
        "candles_connector": args.connector,
        "candles_trading_pair": args.pair,
        "interval": interval,
        "rsi_length": args.rsi_length,
        "rsi_long_threshold": rsi_long,
        "rsi_short_threshold": rsi_short,
        # TT as a directional regime filter, RSI as the entry trigger within it.
        "tt_enabled": True,
        "tt_length": args.tt_length,
        "tt_signal_mode": "state",
        "tt_require_rsi": True,
        "total_amount_quote": args.amount,
        "leverage": args.leverage,
        "max_executors_per_side": 1,
        "cooldown_time": args.cooldown,
        "take_profit": tp,
        "stop_loss": sl,
        "time_limit": args.time_limit,
    }


def _submit(base: str, headers: dict, cfg: dict, args) -> str:
    payload = {
        "start_time": args.start,
        "end_time": args.end,
        "backtesting_resolution": args.resolution,
        "trade_cost": args.trade_cost,
        "config": cfg,
    }
    req = urllib.request.Request(
        f"{base}/backtesting/tasks",
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())["task_id"]


def _poll(base: str, headers: dict, task_id: str, timeout_s: int) -> dict:
    deadline = time.time() + timeout_s
    task: dict = {}
    while time.time() < deadline:
        time.sleep(3)
        req = urllib.request.Request(f"{base}/backtesting/tasks/{task_id}", headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            task = json.loads(resp.read())
        if task.get("status") in ("completed", "failed", "cancelled"):
            break
    return task


def _run_one(base, headers, args, interval, tp, sl, rsi_long, rsi_short) -> dict:
    label = f"{interval} tp{tp} sl{sl} rsi{rsi_long}/{rsi_short}"
    row = {
        "interval": interval, "tp": tp, "sl": sl,
        "rsi_long": rsi_long, "rsi_short": rsi_short,
        "tp_margin_pct": tp * args.leverage * 100.0,
        "sl_margin_pct": sl * args.leverage * 100.0,
        "rr": (tp / sl) if sl else None,
    }
    cfg = _build_config(args, interval, tp, sl, rsi_long, rsi_short)
    try:
        task_id = _submit(base, headers, cfg, args)
    except urllib.error.URLError as exc:
        row.update(status="submit_error", error=str(exc))
        return row
    print(f"  [{label}] task {task_id} polling...", flush=True)
    task = _poll(base, headers, task_id, args.timeout)
    status = task.get("status")
    if status != "completed":
        row.update(status=status or "unknown", task_id=task_id,
                   error=str(task.get("error", "did not complete"))[:200])
        return row

    res = (task.get("result") or {}).get("results") or {}
    trades = res.get("total_positions", 0) or 0
    span_days = max(1.0, (args.end - args.start) / 86400.0)
    row.update(
        status="completed", task_id=task_id,
        net_pnl_quote=res.get("net_pnl_quote", 0.0),
        net_pnl_pct=res.get("net_pnl", 0.0),
        trades=trades,
        trades_per_day=round(trades / span_days, 2),
        win_rate=res.get("accuracy", 0.0),
        profit_factor=res.get("profit_factor", 0.0),
        sharpe=res.get("sharpe_ratio", 0.0),
        max_drawdown=res.get("max_drawdown_pct", 0.0),
    )
    return row


def _parse_rsi_grid(spec: str) -> list[tuple[float, float]]:
    out = []
    for pair in spec.split(","):
        pair = pair.strip()
        if not pair:
            continue
        lo, hi = pair.split("/")
        out.append((float(lo), float(hi)))
    return out


def _parse_floats(spec: str) -> list[float]:
    return [float(x.strip()) for x in spec.split(",") if x.strip()]


def _print_table(rows: list[dict], args) -> None:
    completed = [r for r in rows if r.get("status") == "completed"]
    completed.sort(key=lambda r: r.get("net_pnl_quote", 0.0), reverse=True)
    print("\n" + "=" * 104)
    print("TT-DIRECTION SCALP SWEEP (rsi_v1: TT state filter + RSI entry)")
    print(f"  market={args.connector} {args.pair}  leverage={args.leverage}x  "
          f"window={args.days}d  resolution={args.resolution}  trade_cost={args.trade_cost}")
    print(f"  ranked by net_pnl_quote on ${args.amount:.0f} notional base")
    print("=" * 104)
    hdr = (f"{'interval':>7} | {'tp%px':>6} | {'sl%px':>6} | {'rsi':>7} | {'R:R':>4} | "
           f"{'net$':>9} | {'net%':>7} | {'trades':>6} | {'t/day':>5} | {'win%':>5} | {'PF':>5} | {'DD%':>6}")
    print(hdr)
    print("-" * len(hdr))
    for r in completed:
        print(f"{r['interval']:>7} | {r['tp']*100:>6.3f} | {r['sl']*100:>6.3f} | "
              f"{int(r['rsi_long'])}/{int(r['rsi_short']):<3} | {r['rr']:>4.2f} | "
              f"{r['net_pnl_quote']:>9.2f} | {r['net_pnl_pct']*100:>6.2f}% | {r['trades']:>6} | "
              f"{r['trades_per_day']:>5.2f} | {r['win_rate']*100:>4.1f}% | "
              f"{r['profit_factor']:>5.2f} | {r['max_drawdown']*100:>5.2f}%")
    failed = [r for r in rows if r.get("status") != "completed"]
    if failed:
        print("-" * len(hdr))
        for r in failed:
            print(f"{r['interval']:>7} | tp{r['tp']} sl{r['sl']} rsi{r['rsi_long']}/{r['rsi_short']}"
                  f" -> {r.get('status')}: {r.get('error','')[:80]}")
    print("=" * 104)
    if completed:
        best = completed[0]
        verdict = "NET-POSITIVE" if best["net_pnl_quote"] > 0 else "still negative"
        print(f"BEST: {best['interval']} tp{best['tp']} sl{best['sl']} "
              f"rsi{int(best['rsi_long'])}/{int(best['rsi_short'])} -> "
              f"net ${best['net_pnl_quote']:.2f} ({verdict}), "
              f"win {best['win_rate']*100:.1f}%, {best['trades_per_day']:.2f} trades/day, "
              f"PF {best['profit_factor']:.2f}, DD {best['max_drawdown']*100:.2f}%")
        print(f"  TP {best['tp']*100:.3f}% price = +{best['tp_margin_pct']:.1f}% margin at "
              f"{args.leverage}x; SL {best['sl']*100:.3f}% price = -{best['sl_margin_pct']:.1f}% margin")


def parse_args(argv: list[str]) -> argparse.Namespace:
    now = int(time.time())
    p = argparse.ArgumentParser(description="Sweep TT-direction RSI scalp configs")
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--auth", default="admin:admin")
    p.add_argument("--connector", default="okx_perpetual")
    p.add_argument("--pair", default="BTC-USDT")
    p.add_argument("--interval", default="5m", help="single strategy interval, e.g. 5m or 15m")
    p.add_argument("--days", type=int, default=30, help="lookback window in days")
    p.add_argument("--start", type=int, default=None, help="explicit start epoch (overrides --days)")
    p.add_argument("--end", type=int, default=None, help="explicit end epoch (overrides now)")
    p.add_argument("--resolution", default="1m")
    p.add_argument("--rsi-length", type=int, default=14, dest="rsi_length")
    p.add_argument("--tt-length", type=int, default=10, dest="tt_length")
    p.add_argument("--tp-grid", default="0.0025,0.00333,0.005", dest="tp_grid",
                   help="comma list of take_profit PRICE fractions")
    p.add_argument("--sl-grid", default="0.004,0.005,0.00667", dest="sl_grid",
                   help="comma list of stop_loss PRICE fractions")
    p.add_argument("--rsi-grid", default="20/80,25/75", dest="rsi_grid",
                   help="comma list of long/short RSI thresholds, e.g. 20/80,25/75")
    p.add_argument("--leverage", type=int, default=30)
    p.add_argument("--amount", type=float, default=1000.0, dest="amount")
    p.add_argument("--cooldown", type=int, default=300)
    p.add_argument("--time-limit", type=int, default=None, dest="time_limit",
                   help="optional time-limit barrier seconds; omitted = none")
    # Hyperliquid perp taker ~0.045%/leg; raise it to stress fees + mark-stop slippage.
    p.add_argument("--trade-cost", type=float, default=0.00045, dest="trade_cost")
    p.add_argument("--timeout", type=int, default=900, help="poll timeout per run (seconds)")
    p.add_argument("--out", default=None, help="path to write results JSON")
    args = p.parse_args(argv)
    args.end = args.end or now
    args.start = args.start or (args.end - args.days * 86400)
    args.days = max(1, round((args.end - args.start) / 86400))
    return args


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    base = args.base_url.rstrip("/")
    headers = _headers(args.auth)

    err = validate_backtest_intervals(args.start, args.end, args.interval, args.resolution, True)
    if err:
        print(f"Interval validation failed: {err}", file=sys.stderr)
        return 1

    tps = _parse_floats(args.tp_grid)
    sls = _parse_floats(args.sl_grid)
    rsis = _parse_rsi_grid(args.rsi_grid)
    combos = [(tp, sl, rl, rh) for tp in tps for sl in sls for (rl, rh) in rsis]
    print(f"Sweeping {len(combos)} configs on {args.interval}/{args.days}d "
          f"(sequential; ~est {len(combos)} x poll). trade_cost={args.trade_cost}", flush=True)

    rows = []
    for i, (tp, sl, rl, rh) in enumerate(combos, 1):
        print(f"[{i}/{len(combos)}]", flush=True)
        rows.append(_run_one(base, headers, args, args.interval, tp, sl, rl, rh))

    _print_table(rows, args)

    out = args.out or f"reports/tt_scalp_sweep_{args.interval}_{args.days}d.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as f:
        json.dump({"args": vars(args), "rows": rows}, f, indent=2)
    print(f"\nWrote {out}")

    return 0 if any(r.get("status") == "completed" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
