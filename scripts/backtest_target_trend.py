#!/usr/bin/env python3
"""Backtest the Big Beluga Target Trend flip signal on its own.

Submits a `target_trend_v1` backtest (flip-only entries, fixed take-profit, no
stop, exit on opposite flip) to the hummingbot-api backtesting engine for one or
more intervals and prints a side-by-side PnL / win-rate / verdict report.

This is read-only against the engine: it only POSTs backtest tasks and polls
results. It does not touch the Opus brain, the live Target Trend chart overlay,
or any saved bot configuration.

Example:
    python scripts/backtest_target_trend.py --intervals 5m,15m --days 180

Heikin Ashi mode (--candle-type heikin_ashi) runs a LOCAL simulator instead of
the engine (which cannot transform candles): TT flips are computed on
HA-transformed candles while fills happen at raw prices, and a standard-candle
run through the SAME local simulator is printed alongside for a fair
comparison.

Take-profit is expressed as **margin ROI** (e.g. 0.10 = +10% on margin) and is
converted to the engine's price-move barrier via the configured leverage:
    price_take_profit = take_profit_roi / leverage
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.error
import urllib.request

from condor.backtest_intervals import validate_backtest_intervals


def _headers(auth: str) -> dict:
    token = base64.b64encode(auth.encode()).decode()
    return {"Authorization": f"Basic {token}", "Content-Type": "application/json"}


def _build_config(args, interval: str) -> dict:
    tp_price = args.take_profit_roi / args.leverage
    sl_price = None if args.stop_loss_roi is None else args.stop_loss_roi / args.leverage
    cfg = {
        "id": "",
        "controller_name": args.controller_name,
        "controller_type": "directional_trading",
        "connector_name": args.connector,
        "trading_pair": args.pair,
        "candles_connector": args.connector,
        "candles_trading_pair": args.pair,
        "interval": interval,
        "tt_length": args.tt_length,
        "total_amount_quote": args.amount,
        "leverage": args.leverage,
        "max_executors_per_side": 1,
        "cooldown_time": args.cooldown,
        "exit_on_opposite_signal": True,
        "take_profit": tp_price,
        "stop_loss": sl_price,
        "time_limit": args.time_limit,
    }
    if args.controller_name == "target_trend_ha_v1":
        cfg.update({
            "candle_type": args.candle_type_engine,
            "rsi_enabled": args.rsi_enabled,
            "rsi_length": args.rsi_length,
            "rsi_candle_type": args.rsi_candle_type,
            "rsi_long_min": args.rsi_long_min,
            "rsi_long_max": args.rsi_long_max,
            "rsi_short_min": args.rsi_short_min,
            "rsi_short_max": args.rsi_short_max,
        })
    return cfg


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
        time.sleep(2)
        req = urllib.request.Request(f"{base}/backtesting/tasks/{task_id}", headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            task = json.loads(resp.read())
        status = task.get("status")
        if status in ("completed", "failed", "cancelled"):
            break
    return task


def _run_interval(base: str, headers: dict, interval: str, args) -> dict:
    err = validate_backtest_intervals(args.start, args.end, interval, args.resolution, True)
    if err:
        return {"interval": interval, "status": "skipped", "error": err}

    cfg = _build_config(args, interval)
    print(f"[{interval}] submitting backtest ({args.connector} {args.pair}, "
          f"resolution={args.resolution})...")
    try:
        task_id = _submit(base, headers, cfg, args)
    except urllib.error.URLError as exc:
        return {"interval": interval, "status": "error", "error": f"submit failed: {exc}"}
    print(f"[{interval}] task {task_id} submitted; polling...")

    task = _poll(base, headers, task_id, args.timeout)
    status = task.get("status")
    if status != "completed":
        return {
            "interval": interval,
            "status": status or "unknown",
            "error": task.get("error", "did not complete"),
        }

    results = (task.get("result") or {}).get("results") or {}
    return {
        "interval": interval,
        "status": "completed",
        "task_id": task_id,
        "net_pnl_quote": results.get("net_pnl_quote", 0.0),
        "net_pnl_pct": results.get("net_pnl", 0.0),
        "total_positions": results.get("total_positions", 0),
        "win_signals": results.get("win_signals", 0),
        "accuracy": results.get("accuracy", 0.0),
        "sharpe_ratio": results.get("sharpe_ratio", 0.0),
    }


# ── Local (in-process) simulation — supports Heikin Ashi signal candles ──

_WARMUP_BARS = 650  # TT_MIN_BARS (400) + RMA convergence margin
_INTERVAL_SEC = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


async def _fetch_history(args, interval: str) -> list[dict]:
    from hummingbot_api_client import HummingbotAPIClient

    interval_sec = _INTERVAL_SEC.get(interval)
    if not interval_sec:
        raise ValueError(f"unsupported interval for local mode: {interval}")
    start = args.start - _WARMUP_BARS * interval_sec

    user, _, password = args.auth.partition(":")
    client = HummingbotAPIClient(base_url=args.base_url, username=user, password=password)
    await client.init()
    try:
        raw = await client.market_data.get_historical_candles(
            connector_name=args.connector,
            trading_pair=args.pair,
            interval=interval,
            start_time=start,
            end_time=args.end,
        )
    finally:
        await client.close()

    if isinstance(raw, dict):
        raw = raw.get("data") or raw.get("candles") or raw.get("result") or []
    out = []
    for c in raw or []:
        try:
            if isinstance(c, dict):
                ts = float(c.get("timestamp", c.get("t", 0)))
                o, h = float(c.get("open", c.get("o"))), float(c.get("high", c.get("h")))
                l, cl = float(c.get("low", c.get("l"))), float(c.get("close", c.get("c")))
            elif isinstance(c, (list, tuple)) and len(c) >= 6:
                ts, o, h, l, cl = float(c[0]), float(c[1]), float(c[2]), float(c[3]), float(c[4])
            else:
                continue
            if ts > 1e12:
                ts /= 1000.0
            out.append({"ts": ts, "o": o, "h": h, "l": l, "c": cl})
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda x: x["ts"])
    return out


def _run_interval_local(interval: str, args) -> list[dict]:
    """Run standard + heikin_ashi through the local simulator for one interval."""
    import asyncio

    from condor.tt_local_backtest import run_tt_backtest

    try:
        candles = asyncio.run(_fetch_history(args, interval))
    except Exception as exc:
        return [{"interval": interval, "status": "error", "error": f"candle fetch failed: {exc}"}]
    if len(candles) < _WARMUP_BARS:
        return [{
            "interval": interval, "status": "skipped",
            "error": f"only {len(candles)} bars (need {_WARMUP_BARS} for warm-up)",
        }]

    window_start_idx = next(
        (i for i, c in enumerate(candles) if c["ts"] >= args.start), len(candles)
    )
    tp_price = args.take_profit_roi / args.leverage
    sl_price = None if args.stop_loss_roi is None else args.stop_loss_roi / args.leverage

    rows = []
    for ctype in ("standard", "heikin_ashi"):
        print(f"[{interval}/{ctype}] simulating locally on {len(candles)} bars...")
        result = run_tt_backtest(
            candles,
            length=args.tt_length,
            candle_type=ctype,
            tp_price=tp_price,
            sl_price=sl_price,
            trade_cost=args.trade_cost,
            min_signal_index=window_start_idx,
        )
        if result is None:
            rows.append({"interval": f"{interval}/{ctype}", "status": "error",
                         "error": "TT warm-up not satisfied"})
            continue
        closed = [t for t in result["trades"] if t["reason"] != "open"]
        rows.append({
            "interval": f"{interval}/{'HA' if ctype == 'heikin_ashi' else 'std'}",
            "status": "completed",
            "task_id": "local",
            "net_pnl_quote": result["net_pnl_pct"] * args.amount * args.leverage,
            "net_pnl_pct": result["net_pnl_pct"] * args.leverage,
            "total_positions": len(closed),
            "win_signals": result["wins"],
            "accuracy": result["wins"] / len(closed) if closed else 0.0,
            "sharpe_ratio": 0.0,  # not computed locally
        })
    return rows


def _print_report(rows: list[dict], args) -> None:
    tp_price = args.take_profit_roi / args.leverage
    print("\n" + "=" * 72)
    print("TARGET TREND FLIP-ONLY BACKTEST")
    print(f"  market={args.connector} {args.pair}  leverage={args.leverage}x")
    print(f"  take_profit={args.take_profit_roi:.2%} margin ROI -> {tp_price:.4%} price move")
    print(f"  stop_loss={'none' if args.stop_loss_roi is None else f'{args.stop_loss_roi:.2%} ROI'}"
          f"  exit_on_opposite_flip=True  window={args.days}d")
    print("=" * 72)
    header = f"{'interval':>8} | {'status':>10} | {'net_pnl_quote':>14} | {'net_pnl%':>9} | {'trades':>6} | {'win%':>6} | {'sharpe':>7}"
    print(header)
    print("-" * len(header))
    for r in rows:
        if r["status"] != "completed":
            print(f"{r['interval']:>8} | {r['status']:>10} | {r.get('error', '')}")
            continue
        win_pct = (r["win_signals"] / r["total_positions"] * 100) if r["total_positions"] else 0.0
        print(
            f"{r['interval']:>8} | {'completed':>10} | "
            f"{r['net_pnl_quote']:>14.2f} | {r['net_pnl_pct'] * 100:>8.2f}% | "
            f"{r['total_positions']:>6} | {win_pct:>5.1f}% | {r['sharpe_ratio']:>7.2f}"
        )
    print("-" * len(header))
    for r in rows:
        if r["status"] != "completed":
            continue
        verdict = "PROFITABLE" if r["net_pnl_quote"] > 0 else "UNPROFITABLE"
        if r["total_positions"] == 0:
            verdict = "NO TRADES (warmup/no flips in window)"
        print(f"  {r['interval']}: {verdict}")
    print("=" * 72)


def parse_args(argv: list[str]) -> argparse.Namespace:
    now = int(time.time())
    p = argparse.ArgumentParser(description="Backtest Target Trend flip-only strategy")
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--auth", default="admin:admin", help="basic auth user:pass")
    # The hummingbot backtest engine excludes hyperliquid_perpetual; okx_perpetual
    # BTC-USDT is the established proxy (live trading stays on Hyperliquid BTC-USD).
    p.add_argument("--connector", default="okx_perpetual")
    p.add_argument("--pair", default="BTC-USDT")
    p.add_argument("--intervals", default="5m,15m", help="comma-separated, e.g. 5m,15m")
    p.add_argument("--days", type=int, default=180, help="lookback window in days")
    p.add_argument("--resolution", default="1m", help="simulation resolution (must be <= interval)")
    p.add_argument("--tt-length", type=int, default=10, dest="tt_length")
    p.add_argument("--take-profit-roi", type=float, default=0.10, dest="take_profit_roi",
                   help="take profit as margin ROI fraction (0.10 = +10%%); price barrier = roi/leverage")
    p.add_argument("--stop-loss-roi", type=float, default=None, dest="stop_loss_roi",
                   help="optional stop loss as margin ROI fraction; omitted = no stop")
    p.add_argument("--leverage", type=int, default=5)
    p.add_argument("--amount", type=float, default=1000.0, dest="amount",
                   help="total_amount_quote")
    p.add_argument("--cooldown", type=int, default=300, help="cooldown seconds between entries")
    p.add_argument("--time-limit", type=int, default=None, dest="time_limit",
                   help="optional time-limit barrier in seconds; omitted = none")
    p.add_argument("--trade-cost", type=float, default=0.0002, dest="trade_cost")
    p.add_argument("--candle-type", default="standard", dest="candle_type",
                   choices=("standard", "heikin_ashi"),
                   help="heikin_ashi runs a LOCAL simulator (TT flips on HA candles, "
                        "fills at raw prices) with a standard run alongside for comparison")
    p.add_argument("--controller-name", default="target_trend_v1", dest="controller_name",
                   choices=("target_trend_v1", "target_trend_ha_v1"),
                   help="engine controller; target_trend_ha_v1 = HA candles + optional "
                        "RSI confluence (upload it first via scripts/upload_tt_ha_controller.py)")
    p.add_argument("--candle-type-engine", default="heikin_ashi", dest="candle_type_engine",
                   choices=("standard", "heikin_ashi"),
                   help="candle basis for target_trend_ha_v1 engine runs")
    p.add_argument("--rsi-enabled", action="store_true", dest="rsi_enabled",
                   help="gate target_trend_ha_v1 flip entries on RSI band confluence")
    p.add_argument("--rsi-length", type=int, default=14, dest="rsi_length")
    p.add_argument("--rsi-candle-type", default="heikin_ashi", dest="rsi_candle_type",
                   choices=("standard", "heikin_ashi"))
    p.add_argument("--rsi-long-min", type=float, default=0.0, dest="rsi_long_min")
    p.add_argument("--rsi-long-max", type=float, default=100.0, dest="rsi_long_max")
    p.add_argument("--rsi-short-min", type=float, default=0.0, dest="rsi_short_min")
    p.add_argument("--rsi-short-max", type=float, default=100.0, dest="rsi_short_max")
    p.add_argument("--timeout", type=int, default=1200,
                   help="poll timeout per interval (seconds); 180d/1m backtests take ~12-15 min each")
    args = p.parse_args(argv)
    args.end = now
    args.start = now - args.days * 86400
    return args


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    base = args.base_url.rstrip("/")
    headers = _headers(args.auth)
    intervals = [s.strip() for s in args.intervals.split(",") if s.strip()]

    if args.candle_type == "heikin_ashi":
        rows = [row for interval in intervals for row in _run_interval_local(interval, args)]
    else:
        rows = [_run_interval(base, headers, interval, args) for interval in intervals]
    _print_report(rows, args)

    completed = [r for r in rows if r["status"] == "completed"]
    if not completed:
        print("No interval completed successfully.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
