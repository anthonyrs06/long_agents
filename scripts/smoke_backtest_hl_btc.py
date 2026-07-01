#!/usr/bin/env python3
"""Smoke test: hl_btc_rsi_70_20 backtest payload size, metrics, and interval validation."""

from __future__ import annotations

import json
import sys
import time
import urllib.request
import base64

import yaml

from condor.backtest_intervals import validate_backtest_intervals

AUTH = base64.b64encode(b"admin:admin").decode()
HEADERS = {"Authorization": f"Basic {AUTH}", "Content-Type": "application/json"}
BASE = "http://localhost:8000"
CONFIG_PATH = (
    "/Users/anthony.sadarangani/source/condor/hummingbot-api/"
    "bots/conf/controllers/hl_btc_rsi_70_20.yml"
)
MAX_JSON_BYTES = 5 * 1024 * 1024


def _submit_and_wait(cfg: dict, start: int, end: int, resolution: str) -> dict:
    payload = {
        "start_time": start,
        "end_time": end,
        "backtesting_resolution": resolution,
        "trade_cost": 0.0002,
        "config": cfg,
    }
    req = urllib.request.Request(
        f"{BASE}/backtesting/tasks",
        data=json.dumps(payload).encode(),
        headers=HEADERS,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        task_id = json.loads(resp.read())["task_id"]
    print(f"submitted task {task_id} interval={cfg.get('interval')} resolution={resolution}")

    task: dict = {}
    for _ in range(120):
        time.sleep(2)
        req = urllib.request.Request(
            f"{BASE}/backtesting/tasks/{task_id}",
            headers=HEADERS,
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            task = json.loads(resp.read())
        status = task.get("status")
        print(f"  status={status}")
        if status in ("completed", "failed"):
            break
    return task


def _assert_completed(task: dict, label: str) -> list[str]:
    failures: list[str] = []
    if task.get("status") != "completed":
        failures.append(f"{label}: task did not complete ({task.get('error', 'unknown')})")
        return failures

    result = task.get("result") or {}
    raw = json.dumps(result)
    size = len(raw)
    metrics = result.get("results") or {}
    executors = len(result.get("executors") or [])
    processed = result.get("processed_data") or {}
    ts_len = len(processed.get("timestamp") or {})

    print(f"  json_bytes={size} executors={executors} timestamp_points={ts_len}")
    print(f"  net_pnl={metrics.get('net_pnl')}")

    if size >= MAX_JSON_BYTES:
        failures.append(f"{label}: payload too large ({size})")
    if executors == 0:
        failures.append(f"{label}: zero executors")
    if ts_len == 0:
        failures.append(f"{label}: no chart timestamp data")
    return failures


def test_validation_rejects_short_1h_window() -> list[str]:
    failures: list[str] = []
    now = int(time.time())
    start = now - 7 * 86400
    end = now
    msg = validate_backtest_intervals(start, end, "1h", "1m", True)
    if msg is None:
        failures.append("expected 1W+1h to be rejected by warmup validation")
    else:
        print(f"validation OK: {msg}")
    return failures


def main() -> int:
    with open(CONFIG_PATH) as f:
        base_cfg = yaml.safe_load(f)
    base_cfg.pop("backtesting_resolution", None)

    end = int(time.time())
    start_30d = end - 30 * 24 * 3600

    failures: list[str] = []
    failures.extend(test_validation_rejects_short_1h_window())

    matrix = [
        ("15m/1m", {**base_cfg, "interval": "15m"}, "1m"),
        ("1h/1m", {**base_cfg, "interval": "1h"}, "1m"),
    ]
    for label, cfg, resolution in matrix:
        task = _submit_and_wait(cfg, start_30d, end, resolution)
        failures.extend(_assert_completed(task, label))

    if failures:
        print("FAIL:", "; ".join(failures))
        return 1

    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
