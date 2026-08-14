"""Merge Hummingbot Active executors with Condor open memory for flip decisions."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from condor.webhook.ledger import TradeLedger
from condor.webhook.sides import executor_side_from_dict

log = logging.getLogger(__name__)

_TERMINATED = frozenset({"terminated", "completed", "failed", "stopped", "closed"})

ListHbFn = Callable[..., Awaitable[list[dict[str, Any]]]]
GetDetailFn = Callable[..., Awaitable[dict[str, Any] | None]]


@dataclass
class OpenSetResult:
    executors: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    fail_closed: bool = False

    @property
    def ok(self) -> bool:
        return not self.fail_closed and self.error is None


def _executor_id(ex: dict[str, Any]) -> str:
    return str(ex.get("executor_id") or ex.get("id") or "")


def _is_active(ex: dict[str, Any]) -> bool:
    status = str(ex.get("status") or ex.get("executor_status") or "").lower()
    return status not in _TERMINATED


def open_ids_from_ledger(ledger: TradeLedger, strategy_id: str, *, limit: int = 500) -> list[str]:
    """Return executor IDs with an entry and no subsequent exit (oldest-first)."""
    events = ledger.read_events(strategy_id, limit=limit)
    # read_events is newest-first; scan oldest→newest for set semantics.
    chronological = list(reversed(events))
    open_ids: dict[str, None] = {}
    for ev in chronological:
        kind = str(ev.get("event") or "")
        eid = str(ev.get("executor_id") or "")
        if kind == "entry" and eid:
            open_ids[eid] = None
        elif kind == "exit" and eid:
            open_ids.pop(eid, None)
        elif kind == "flip_close":
            for cid in ev.get("closed_ids") or []:
                open_ids.pop(str(cid), None)
            if eid:
                open_ids.pop(eid, None)
    return list(open_ids.keys())


def open_ids_from_bindings(bindings: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for b in bindings:
        eid = str(b.get("executor_id") or "")
        if eid and not b.get("exit_recorded"):
            out.append(eid)
    return out


async def resolve_open_executors(
    *,
    list_hb: ListHbFn,
    memory_ids: list[str] | None = None,
    get_detail: GetDetailFn | None = None,
    strategy: Any = None,
) -> OpenSetResult:
    """HB Active ∪ Condor memory. Fail-closed when memory says open but detail fetch fails."""
    try:
        if strategy is not None:
            try:
                hb_items = await list_hb(strategy=strategy)
            except TypeError:
                hb_items = await list_hb()
        else:
            hb_items = await list_hb()
    except Exception as exc:
        return OpenSetResult(error=str(exc), fail_closed=True)

    by_id: dict[str, dict[str, Any]] = {}
    for ex in hb_items or []:
        if not isinstance(ex, dict):
            continue
        if not _is_active(ex):
            continue
        eid = _executor_id(ex)
        if eid:
            by_id[eid] = ex

    missing = [eid for eid in (memory_ids or []) if eid and eid not in by_id]
    if missing and get_detail is None:
        return OpenSetResult(
            error=f"open memory without detail probe: {missing[:3]}",
            fail_closed=True,
        )

    for eid in missing:
        assert get_detail is not None
        try:
            try:
                detail = await get_detail(executor_id=eid, strategy=strategy)
            except TypeError:
                detail = await get_detail(eid)
        except Exception as exc:
            log.warning("get_executor_detail failed for %s: %s", eid, exc)
            return OpenSetResult(error=f"detail_failed:{eid}:{exc}", fail_closed=True)

        if not detail:
            # Gone from HB — treat as closed (do not block ENTER).
            continue
        if _is_active(detail):
            # Ensure side is visible for legacy _executor_side.
            if executor_side_from_dict(detail) is not None:
                by_id[eid] = detail

    return OpenSetResult(executors=list(by_id.values()))
