"""Per-agent live event feed for real-time UI observability.

TickEngine emits lightweight events here as a tick unfolds (lifecycle,
reasoning text, tool calls, risk decisions). Each event lands in a per-agent
ring buffer (served by GET /agents/{slug}/live for page loads) and is
broadcast on the ``agent_live:{slug}`` WebSocket channel for live appends.

Emitting is always fail-safe: a missing event loop or a broken WS layer must
never affect the trading tick.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any

log = logging.getLogger(__name__)

MAX_EVENTS = 300


class _Feed:
    __slots__ = ("events", "seq")

    def __init__(self):
        self.events: deque[dict[str, Any]] = deque(maxlen=MAX_EVENTS)
        self.seq = 0


_feeds: dict[str, _Feed] = {}


async def _broadcast(channel: str, data: dict[str, Any]) -> None:
    from condor.web.ws_manager import get_ws_manager

    await get_ws_manager().broadcast(channel, data)


async def _safe_broadcast(channel: str, data: dict[str, Any]) -> None:
    try:
        await _broadcast(channel, data)
    except Exception:
        log.debug("Live feed broadcast failed for %s", channel, exc_info=True)


def emit(slug: str, event_type: str, **payload: Any) -> dict[str, Any]:
    """Record an event and broadcast it. Never raises."""
    feed = _feeds.get(slug)
    if feed is None:
        feed = _feeds[slug] = _Feed()
    feed.seq += 1
    event: dict[str, Any] = {"seq": feed.seq, "ts": time.time(), "type": event_type}
    event.update(payload)
    feed.events.append(event)

    try:
        asyncio.get_running_loop()
        asyncio.ensure_future(_safe_broadcast(f"agent_live:{slug}", event))
    except RuntimeError:
        pass  # no loop (sync context) -- buffer only
    except Exception:
        log.debug("Live feed emit scheduling failed", exc_info=True)
    return event


def get_events(slug: str, since_seq: int = 0) -> list[dict[str, Any]]:
    """Return buffered events for an agent, optionally after a sequence number."""
    feed = _feeds.get(slug)
    if feed is None:
        return []
    return [e for e in feed.events if e["seq"] > since_seq]


def reset(slug: str | None = None) -> None:
    """Clear feeds (tests / agent deletion)."""
    if slug is None:
        _feeds.clear()
    else:
        _feeds.pop(slug, None)
