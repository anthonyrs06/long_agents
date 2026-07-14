"""TDD: webhook trade context includes HA candles and Target Trend."""

from __future__ import annotations

from condor.webhook.context import build_context_from_candles
from condor.webhook.ledger import TradeLedger


def _make_candles(n: int = 220, start: float = 100.0) -> list[dict]:
    out = []
    price = start
    for i in range(n):
        o = price
        c = price + (0.2 if i % 3 else -0.1)
        h = max(o, c) + 0.5
        l = min(o, c) - 0.5
        out.append({"timestamp": i, "open": o, "high": h, "low": l, "close": c, "volume": 10 + i})
        price = c
    return out


def test_build_context_includes_ha_and_tt_keys():
    from condor.trading_agent.indicators import TT_MIN_BARS

    candles = _make_candles(n=TT_MIN_BARS + 20)
    ctx = build_context_from_candles(
        mid=120.0,
        candles_by_interval={"1m": candles[:60], "5m": candles, "15m": candles, "1h": candles},
    )
    assert ctx["mid"] == 120.0
    assert "1m" in ctx["candles_raw"]
    assert "5m" in ctx["candles_ha"]
    assert len(ctx["candles_ha"]["5m"]) > 0
    assert "o" in ctx["candles_ha"]["5m"][0]
    assert ctx["target_trend_raw"]["5m"].get("available") is True
    assert ctx["target_trend_ha"]["5m"].get("available") is True


def test_ledger_writes_jsonl_and_context(tmp_path):
    ledger = TradeLedger(tmp_path)
    path = ledger.append_event("tv_btc", {"event": "entry", "trade_id": "t1"})
    assert path.exists()
    ctx_path = ledger.write_context("tv_btc", "t1", "entry", {"mid": 1})
    assert ctx_path.exists()
    assert "mid" in ctx_path.read_text()
