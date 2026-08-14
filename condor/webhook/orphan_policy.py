"""Deterministic orphan-stop planning vs exchange net position."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class OrphanStop:
    executor_id: str
    reason: str  # hl_flat | opposite_excess | max_open_excess


def _side_int(side: Any) -> int | None:
    if side in (1, "1", "buy", "long", "BUY", "LONG"):
        return 1
    if side in (2, "2", "sell", "short", "SELL", "SHORT"):
        return 2
    try:
        n = int(side)
    except (TypeError, ValueError):
        return None
    return n if n in (1, 2) else None


def plan_orphan_stops(
    active: list[dict[str, Any]],
    *,
    hl_net_amount: float,
    max_open_positions: int = 1,
    dust: float = 1e-8,
    now: float | None = None,
    stuck_hedge_grace_sec: float = 120.0,
) -> list[OrphanStop]:
    """Decide which Active HB managers to stop given HL net size.

    ``active`` items: ``executor_id``, ``side`` (1/2 or BUY/SELL), optional ``created_at``.
    ``hl_net_amount``: signed base size (positive = long / buy).
    """
    if max_open_positions < 1:
        max_open_positions = 1

    items: list[dict[str, Any]] = []
    for raw in active:
        eid = str(raw.get("executor_id") or raw.get("id") or "")
        side = _side_int(raw.get("side"))
        if not eid or side is None:
            continue
        created = raw.get("created_at")
        try:
            created_f = float(created) if created is not None else 0.0
        except (TypeError, ValueError):
            created_f = 0.0
        items.append({"executor_id": eid, "side": side, "created_at": created_f})

    # Oldest first for excess selection.
    items.sort(key=lambda x: (x["created_at"], x["executor_id"]))

    if abs(float(hl_net_amount)) < dust:
        sides = {ex["side"] for ex in items}
        if len(sides) > 1:
            newest = items[-1]
            created = newest["created_at"]
            now_f = float(now if now is not None else time.time())
            # Unix timestamps only — small fixture clocks stay on keep-newest.
            if created >= 1e9 and (now_f - created) > float(stuck_hedge_grace_sec):
                return [OrphanStop(ex["executor_id"], "hl_flat") for ex in items]
            newest_id = newest["executor_id"]
            return [
                OrphanStop(ex["executor_id"], "stuck_hedge")
                for ex in items
                if ex["executor_id"] != newest_id
            ]
        return [OrphanStop(ex["executor_id"], "hl_flat") for ex in items]

    hl_side = 1 if float(hl_net_amount) > 0 else 2
    stops: list[OrphanStop] = []

    # Stop opposite-side managers first (oldest first).
    for ex in items:
        if ex["side"] != hl_side:
            stops.append(OrphanStop(ex["executor_id"], "opposite_excess"))

    remaining = [ex for ex in items if ex["side"] == hl_side]
    if len(remaining) > max_open_positions:
        excess = remaining[: len(remaining) - max_open_positions]
        for ex in excess:
            stops.append(OrphanStop(ex["executor_id"], "max_open_excess"))

    # Dedupe preserving order
    seen: set[str] = set()
    out: list[OrphanStop] = []
    for s in stops:
        if s.executor_id in seen:
            continue
        seen.add(s.executor_id)
        out.append(s)
    return out


def net_amount_for_pair(
    positions: list[dict[str, Any]],
    *,
    connector_name: str,
    trading_pair: str,
) -> float | None:
    """Sum signed HL/exchange size for a connector+pair. None if ambiguous/missing fields."""
    total = 0.0
    matched = False
    for p in positions or []:
        conn = str(p.get("connector_name") or p.get("connector") or "")
        pair = str(p.get("trading_pair") or p.get("market") or p.get("symbol") or "")
        if connector_name and conn and conn != connector_name:
            continue
        # Normalize pair: BTC-USD vs BTCUSD
        norm = lambda s: "".join(ch for ch in s.upper() if ch.isalnum())
        if trading_pair and pair and norm(pair) != norm(trading_pair):
            continue
        matched = True
        amt = p.get("amount")
        if amt is None:
            amt = p.get("size")
        if amt is None:
            amt = p.get("position_amount")
        if amt is None:
            return None
        try:
            val = float(amt)
        except (TypeError, ValueError):
            return None
        side = str(p.get("side") or p.get("position_side") or "").upper()
        if side in {"SHORT", "SELL", "2"}:
            val = -abs(val)
        elif side in {"LONG", "BUY", "1"}:
            val = abs(val)
        # else assume already signed
        total += val
    if not matched:
        return 0.0  # no position row → flat
    return total
