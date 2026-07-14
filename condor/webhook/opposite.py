"""Opposite-signal policy decisions for webhook strategies."""

from __future__ import annotations

from enum import Enum

from condor.webhook.models import OppositeSignalPolicy


class OppositeDecision(str, Enum):
    ENTER = "enter"
    NOOP_SAME_SIDE = "noop_same_side"
    CLOSE_AND_FLIP = "close_and_flip"
    BLOCK = "block"
    IGNORE = "ignore"


def decide_opposite_signal(
    *,
    incoming_side: int,
    open_sides: list[int],
    policy: OppositeSignalPolicy,
    max_open_positions: int = 1,
) -> OppositeDecision:
    """Decide how to handle an incoming alert given open position sides.

    ``open_sides`` is the list of sides (1/2) for open executors on this strategy.
    """
    if not open_sides:
        return OppositeDecision.ENTER

    # Same-side with max_open_positions == 1 → no pyramid
    if all(s == incoming_side for s in open_sides):
        if len(open_sides) >= max_open_positions:
            return OppositeDecision.NOOP_SAME_SIDE
        return OppositeDecision.ENTER

    # Opposite (or mixed) open exposure
    if policy == OppositeSignalPolicy.BLOCK:
        return OppositeDecision.BLOCK
    if policy == OppositeSignalPolicy.IGNORE:
        return OppositeDecision.IGNORE
    return OppositeDecision.CLOSE_AND_FLIP
