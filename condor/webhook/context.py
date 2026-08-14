"""Capture market context (raw + HA candles, Target Trend) for webhook trades."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from condor.trading_agent.indicators import heikin_ashi, target_trend
from condor.webhook.intervals import candle_key
from condor.webhook.models import WebhookStrategy

CandleFetcher = Callable[..., Awaitable[list[dict[str, Any]]]]


def _ohlc_from_candles(
    candles: list[dict[str, Any]],
) -> tuple[list[float], list[float], list[float], list[float]]:
    opens, highs, lows, closes = [], [], [], []
    for c in candles:
        opens.append(float(c.get("open") or c.get("o") or 0))
        highs.append(float(c.get("high") or c.get("h") or 0))
        lows.append(float(c.get("low") or c.get("l") or 0))
        closes.append(float(c.get("close") or c.get("c") or 0))
    return opens, highs, lows, closes


def _serialize_candles(candles: list[dict[str, Any]], limit: int = 64) -> list[dict[str, Any]]:
    out = []
    for c in candles[-limit:]:
        out.append(
            {
                "ts": c.get("timestamp") or c.get("time") or c.get("t"),
                "o": float(c.get("open") or c.get("o") or 0),
                "h": float(c.get("high") or c.get("h") or 0),
                "l": float(c.get("low") or c.get("l") or 0),
                "c": float(c.get("close") or c.get("c") or 0),
                "v": float(c.get("volume") or c.get("v") or 0),
            }
        )
    return out


def _tt_summary(tt: dict | None) -> dict[str, Any]:
    if not tt:
        return {"trend": 0, "available": False}
    return {
        "available": True,
        "trend": tt.get("trend"),
        "bars_since_flip": tt.get("bars_since_flip"),
        "band": tt.get("band"),
        "close_vs_band_pct": tt.get("close_vs_band_pct"),
        "signal_up": tt.get("signal_up"),
        "signal_dn": tt.get("signal_dn"),
        "close": tt.get("close"),
    }


def build_context_from_candles(
    *,
    mid: float,
    candles_by_interval: dict[str, list[dict[str, Any]]],
    order_book: dict[str, Any] | None = None,
    funding: dict[str, Any] | None = None,
    tt_intervals: tuple[str, ...] = ("5m", "15m", "1h"),
) -> dict[str, Any]:
    """Pure builder: HA transform + TT on raw and HA series."""
    candles_raw: dict[str, list] = {}
    candles_ha: dict[str, list] = {}
    tt_raw: dict[str, Any] = {}
    tt_ha: dict[str, Any] = {}

    for interval, candles in candles_by_interval.items():
        candles_raw[interval] = _serialize_candles(candles)
        opens, highs, lows, closes = _ohlc_from_candles(candles)
        if len(closes) >= 2:
            ha_o, ha_h, ha_l, ha_c = heikin_ashi(opens, highs, lows, closes)
            raw_ser = candles_raw[interval]
            n = len(ha_c)
            start = max(0, n - 64)
            candles_ha[interval] = []
            for i in range(start, n):
                j = i - start  # index into truncated raw_ser
                candles_ha[interval].append(
                    {
                        "ts": raw_ser[j]["ts"] if j < len(raw_ser) else None,
                        "o": ha_o[i],
                        "h": ha_h[i],
                        "l": ha_l[i],
                        "c": ha_c[i],
                        "v": raw_ser[j]["v"] if j < len(raw_ser) else 0,
                    }
                )
        else:
            candles_ha[interval] = []
            ha_h, ha_l, ha_c = highs, lows, closes

        if interval in tt_intervals:
            tt = target_trend(highs, lows, closes) if closes else None
            tt_raw[interval] = _tt_summary(tt)
            if tt is None:
                tt_raw[interval]["reason"] = "insufficient_bars"
            tt_ha_val = target_trend(ha_h, ha_l, ha_c) if ha_c else None
            tt_ha[interval] = _tt_summary(tt_ha_val)
            if tt_ha_val is None:
                tt_ha[interval]["reason"] = "insufficient_bars"

    return {
        "mid": mid,
        "candles_raw": candles_raw,
        "candles_ha": candles_ha,
        "target_trend_raw": tt_raw,
        "target_trend_ha": tt_ha,
        "order_book": order_book or {},
        "funding": funding or {},
    }


async def capture_trade_context(
    strategy: WebhookStrategy,
    *,
    mid: float,
    fetch_candles: CandleFetcher | None = None,
    fetch_order_book: Callable[..., Awaitable[dict]] | None = None,
    fetch_funding: Callable[..., Awaitable[dict]] | None = None,
) -> dict[str, Any]:
    """Fetch market data and build HA/TT context. Safe on fetch failures."""
    candles_by_interval: dict[str, list[dict[str, Any]]] = {}
    intervals = list(strategy.context.candles_raw)
    signal_tf = candle_key(strategy.chart_interval) if strategy.chart_interval else ""
    if signal_tf and signal_tf not in intervals:
        intervals.append(signal_tf)
    for tf in ("5m", "15m", "1h"):
        if tf not in intervals:
            intervals.append(tf)

    if fetch_candles:
        for interval in intervals:
            try:
                candles_by_interval[interval] = await fetch_candles(
                    connector=strategy.connector_name,
                    trading_pair=strategy.trading_pair,
                    interval=interval,
                    max_records=650,
                )
            except Exception:
                candles_by_interval[interval] = []

    order_book: dict[str, Any] = {}
    funding: dict[str, Any] = {}
    if strategy.context.order_book and fetch_order_book:
        try:
            order_book = await fetch_order_book(
                connector=strategy.connector_name,
                trading_pair=strategy.trading_pair,
            )
        except Exception:
            order_book = {}
    if strategy.context.funding and fetch_funding:
        try:
            funding = await fetch_funding(
                connector=strategy.connector_name,
                trading_pair=strategy.trading_pair,
            )
        except Exception:
            funding = {}

    return build_context_from_candles(
        mid=mid,
        candles_by_interval=candles_by_interval,
        order_book=order_book,
        funding=funding,
    )
