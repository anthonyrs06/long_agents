"""Ambiguous-create matching and trading-rule / stale-price preflight helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from condor.webhook.adapter import NormalizedExecutor


@dataclass(frozen=True)
class MatchResult:
    outcome: str  # one | none | many
    executor: NormalizedExecutor | None = None
    matches: list[NormalizedExecutor] = field(default_factory=list)


def _amount_close(a: float | None, b: float, *, rel_tol: float = 1e-9, abs_tol: float = 1e-12) -> bool:
    if a is None:
        return False
    return abs(float(a) - float(b)) <= max(abs_tol, rel_tol * max(abs(float(a)), abs(float(b))))


def match_ambiguous_create(
    recent_executors: Sequence[NormalizedExecutor],
    *,
    pair: str,
    side: int,
    amount: float,
    started_at: float,
    window_sec: float,
) -> MatchResult:
    """Match executors created in the ambiguity window for pair/side/amount."""
    pair_n = str(pair).strip().upper()
    end = float(started_at) + float(window_sec)
    start = float(started_at)
    matches: list[NormalizedExecutor] = []
    for ex in recent_executors:
        if ex.trading_pair and str(ex.trading_pair).strip().upper() != pair_n:
            continue
        if ex.side is not None and int(ex.side) != int(side):
            continue
        if not _amount_close(ex.amount, amount):
            continue
        created = ex.created_at
        if created is None:
            continue
        if created < start or created > end:
            continue
        matches.append(ex)

    if len(matches) == 0:
        return MatchResult(outcome="none")
    if len(matches) == 1:
        return MatchResult(outcome="one", executor=matches[0], matches=matches)
    return MatchResult(outcome="many", matches=matches)


def should_resubmit_after_grace(
    match: MatchResult, elapsed_sec: float, grace_sec: float
) -> bool:
    """Only resubmit when no match exists and the grace interval has elapsed."""
    return match.outcome == "none" and float(elapsed_sec) >= float(grace_sec)


def validate_trading_rules(
    amount: float,
    mid: float,
    rules: dict[str, Any] | None,
) -> None:
    """Raise ValueError when amount/notional violates connector trading rules.

    Stub: checks min_notional, min_amount, and amount_step when present.
    """
    rules = rules or {}
    amt = float(amount)
    if amt <= 0:
        raise ValueError("amount must be positive")

    min_amount = rules.get("min_amount")
    if min_amount is not None and amt + 1e-12 < float(min_amount):
        raise ValueError(f"amount {amt} below min_amount {min_amount}")

    step = rules.get("amount_step") or rules.get("amount_increment")
    if step is not None:
        step_f = float(step)
        if step_f > 0:
            # Integer-multiple check with float tolerance
            units = amt / step_f
            if abs(units - round(units)) > 1e-8:
                raise ValueError(f"amount {amt} not aligned to increment/step {step_f}")

    min_notional = rules.get("min_notional")
    if min_notional is not None:
        notional = amt * float(mid)
        if notional + 1e-9 < float(min_notional):
            raise ValueError(
                f"notional {notional} below min_notional {min_notional}"
            )


def is_stale_price(tv_price: float, mid: float, threshold_pct: float) -> bool:
    """Return True when |tv_price - mid| / mid exceeds threshold_pct."""
    try:
        m = float(mid)
        p = float(tv_price)
        thr = float(threshold_pct)
    except (TypeError, ValueError):
        return False
    if m <= 0 or thr < 0:
        return False
    return abs(p - m) / m > thr
