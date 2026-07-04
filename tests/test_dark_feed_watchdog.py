"""Engine dark-feed watchdog: page the user when core data goes dark.

Notify-only (a data outage is not a risk breach — FLAT-on-missing-data is the
correct agent response; the failure mode was 98 silent ticks)."""

from __future__ import annotations

import asyncio

from condor.trading_agent.engine import (
    DARK_FEED_NOTIFY_AFTER,
    DARK_FEED_RENOTIFY_EVERY,
    TickEngine,
)


def _make_engine(config: dict | None = None) -> TickEngine:
    engine = TickEngine.__new__(TickEngine)
    engine.config = {"execution_mode": "loop", **(config or {})}
    engine.agent_id = "dark_test_brain_1"
    engine._consecutive_dark_ticks = 0
    engine._notifications = []

    async def _notify(msg: str) -> None:
        engine._notifications.append(msg)

    engine._notify = _notify
    return engine


DARK = {"target_trend": "15m: n/a (need ~400 confirmed bars, have 63) — STALE: last bar 6.8h old"}
FAILED = {"market_snapshot": "(core routine 'market_snapshot' not found)"}
HEALTHY = {"target_trend": "15m: BULLISH for 3 bars | band(stop) 60123.0"}


def test_notifies_after_threshold_consecutive_dark_ticks():
    engine = _make_engine()

    async def _run():
        for _ in range(DARK_FEED_NOTIFY_AFTER):
            await engine._check_dark_feeds(DARK)

    asyncio.run(_run())
    assert len(engine._notifications) == 1
    assert "dark" in engine._notifications[0].lower()


def test_failed_routine_counts_as_dark():
    engine = _make_engine()

    async def _run():
        for _ in range(DARK_FEED_NOTIFY_AFTER):
            await engine._check_dark_feeds(FAILED)

    asyncio.run(_run())
    assert len(engine._notifications) == 1


def test_healthy_data_resets_counter():
    engine = _make_engine()

    async def _run():
        for _ in range(DARK_FEED_NOTIFY_AFTER - 1):
            await engine._check_dark_feeds(DARK)
        await engine._check_dark_feeds(HEALTHY)
        for _ in range(DARK_FEED_NOTIFY_AFTER - 1):
            await engine._check_dark_feeds(DARK)

    asyncio.run(_run())
    assert engine._notifications == []


def test_renotify_throttled():
    engine = _make_engine()

    async def _run():
        for _ in range(DARK_FEED_NOTIFY_AFTER + DARK_FEED_RENOTIFY_EVERY * 2):
            await engine._check_dark_feeds(DARK)

    asyncio.run(_run())
    # first at threshold, then one per RENOTIFY_EVERY interval
    assert len(engine._notifications) == 3


def test_zero_config_disables():
    engine = _make_engine({"dark_feed_notify_after": 0})

    async def _run():
        for _ in range(DARK_FEED_NOTIFY_AFTER * 5):
            await engine._check_dark_feeds(DARK)

    asyncio.run(_run())
    assert engine._notifications == []
