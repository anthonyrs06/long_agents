"""Tests for the per-agent live event feed."""

from __future__ import annotations

import asyncio

from condor.trading_agent import live_feed


def setup_function(_fn):
    live_feed.reset()


def _emit(slug, etype, **payload):
    """Emit inside a running loop so broadcast scheduling works."""
    async def go():
        return live_feed.emit(slug, etype, **payload)
    return asyncio.run(go())


def test_emit_appends_event_with_seq_and_ts():
    ev = _emit("fable", "tick_start", tick=3, mode="dry_run")
    assert ev["type"] == "tick_start"
    assert ev["tick"] == 3
    assert ev["seq"] == 1
    assert ev["ts"] > 0

    events = live_feed.get_events("fable")
    assert len(events) == 1
    assert events[0]["seq"] == 1


def test_seq_increases_monotonically_per_agent():
    _emit("fable", "a")
    _emit("fable", "b")
    _emit("other", "c")
    fable = live_feed.get_events("fable")
    assert [e["seq"] for e in fable] == [1, 2]
    # Independent counter per agent
    assert live_feed.get_events("other")[0]["seq"] == 1


def test_get_events_since_seq():
    for i in range(5):
        _emit("fable", "t", i=i)
    out = live_feed.get_events("fable", since_seq=3)
    assert [e["seq"] for e in out] == [4, 5]


def test_ring_buffer_caps_events():
    for i in range(live_feed.MAX_EVENTS + 50):
        _emit("fable", "t", i=i)
    events = live_feed.get_events("fable")
    assert len(events) == live_feed.MAX_EVENTS
    # Oldest evicted, newest kept
    assert events[-1]["i"] == live_feed.MAX_EVENTS + 49


def test_unknown_agent_returns_empty():
    assert live_feed.get_events("ghost") == []


def test_emit_broadcasts_to_agent_channel(monkeypatch):
    sent = []

    async def fake_broadcast(channel, data):
        sent.append((channel, data))

    monkeypatch.setattr(live_feed, "_broadcast", fake_broadcast)

    async def go():
        live_feed.emit("fable", "tool_start", name="manage_executors")
        await asyncio.sleep(0)  # let the scheduled broadcast run

    asyncio.run(go())
    assert len(sent) == 1
    channel, data = sent[0]
    assert channel == "agent_live:fable"
    assert data["type"] == "tool_start"
    assert data["name"] == "manage_executors"


def test_broadcast_failure_is_swallowed(monkeypatch):
    async def boom(channel, data):
        raise RuntimeError("ws down")

    monkeypatch.setattr(live_feed, "_broadcast", boom)

    async def go():
        ev = live_feed.emit("fable", "t")
        await asyncio.sleep(0)
        return ev

    ev = asyncio.run(go())  # must not raise
    assert ev["type"] == "t"
    assert live_feed.get_events("fable")


def test_emit_outside_event_loop_still_buffers():
    """No running loop (e.g. sync test context): event buffers, no crash."""
    ev = live_feed.emit("fable", "t", x=1)
    assert ev["x"] == 1
    assert live_feed.get_events("fable")[0]["x"] == 1
