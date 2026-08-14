"""Frozen API contracts for webhook activity, health, retry, and execution mode."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, TypedDict

ExecutionMode = Literal["legacy", "shadow", "live"]


class ActivityEvent(TypedDict):
    request_id: NotRequired[str | None]
    strategy_id: NotRequired[str | None]
    state: NotRequired[str | None]
    status: NotRequired[str | None]
    ts: NotRequired[str | None]
    retry_count: NotRequired[int]
    terminal_error: NotRequired[str | None]
    event: NotRequired[str | None]
    payload: NotRequired[dict[str, Any]]
    idempotency_key: NotRequired[str | None]
    trade_id: NotRequired[str | None]
    executor_id: NotRequired[str | None]


class QueueStatus(TypedDict):
    pending_count: int
    processing_count: int
    retry_count: int
    dead_letter_count: int
    oldest_queued_age_sec: float | None


class HealthLive(TypedDict):
    status: Literal["ok"]


class HealthReadyChecks(TypedDict):
    sqlite: bool
    worker_heartbeat: bool
    reconcile_complete: bool
    web_url: bool


class HealthReady(TypedDict):
    status: Literal["ok", "not_ready"]
    checks: HealthReadyChecks
    reasons: list[str]


class ManualRetryRequest(TypedDict, total=False):
    """Optional body for manual retry; request_id comes from the path."""

    note: str


class ManualRetryResponse(TypedDict):
    ok: bool
    request_id: str


@dataclass(frozen=True)
class TradesActivityResponse:
    strategy_id: str
    events: list[dict[str, Any]] = field(default_factory=list)
    queue: QueueStatus | None = None
