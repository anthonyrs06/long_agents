"""TDD: ambiguous-create matching and trading-rule preflight stubs."""

from __future__ import annotations

import pytest

from condor.webhook.adapter import NormalizedExecutor
from condor.webhook.submission import (
    MatchResult,
    is_stale_price,
    match_ambiguous_create,
    should_resubmit_after_grace,
    validate_trading_rules,
)


def _ex(
    eid: str,
    *,
    pair: str = "BTC-USD",
    side: int = 1,
    amount: float = 0.01,
    created_at: float = 1000.0,
) -> NormalizedExecutor:
    return NormalizedExecutor(
        executor_id=eid,
        controller_id="ctrl",
        status="running",
        trading_pair=pair,
        side=side,
        amount=amount,
        created_at=created_at,
        close_type=None,
        pnl=None,
        raw={},
    )


def test_match_ambiguous_create_one():
    recent = [
        _ex("a", created_at=1001.0),
        _ex("b", pair="ETH-USD", created_at=1002.0),
    ]
    result = match_ambiguous_create(
        recent,
        pair="BTC-USD",
        side=1,
        amount=0.01,
        started_at=1000.0,
        window_sec=30.0,
    )
    assert isinstance(result, MatchResult)
    assert result.outcome == "one"
    assert result.executor is not None
    assert result.executor.executor_id == "a"


def test_match_ambiguous_create_none():
    recent = [_ex("a", pair="ETH-USD", created_at=1001.0)]
    result = match_ambiguous_create(
        recent,
        pair="BTC-USD",
        side=1,
        amount=0.01,
        started_at=1000.0,
        window_sec=30.0,
    )
    assert result.outcome == "none"
    assert result.executor is None


def test_match_ambiguous_create_many():
    recent = [
        _ex("a", created_at=1001.0),
        _ex("b", created_at=1002.0),
    ]
    result = match_ambiguous_create(
        recent,
        pair="BTC-USD",
        side=1,
        amount=0.01,
        started_at=1000.0,
        window_sec=30.0,
    )
    assert result.outcome == "many"
    assert len(result.matches) == 2


def test_match_respects_window_and_side_amount():
    recent = [
        _ex("old", created_at=900.0),  # outside window
        _ex("wrong_side", side=2, created_at=1001.0),
        _ex("wrong_amt", amount=0.02, created_at=1001.0),
        _ex("ok", created_at=1005.0),
    ]
    result = match_ambiguous_create(
        recent,
        pair="BTC-USD",
        side=1,
        amount=0.01,
        started_at=1000.0,
        window_sec=30.0,
    )
    assert result.outcome == "one"
    assert result.executor.executor_id == "ok"


def test_should_resubmit_only_when_none_and_grace_elapsed():
    none = MatchResult(outcome="none")
    one = MatchResult(outcome="one", executor=_ex("a"))
    many = MatchResult(outcome="many", matches=[_ex("a"), _ex("b")])
    assert should_resubmit_after_grace(none, elapsed_sec=5.0, grace_sec=5.0) is True
    assert should_resubmit_after_grace(none, elapsed_sec=4.9, grace_sec=5.0) is False
    assert should_resubmit_after_grace(one, elapsed_sec=10.0, grace_sec=5.0) is False
    assert should_resubmit_after_grace(many, elapsed_sec=10.0, grace_sec=5.0) is False


def test_validate_trading_rules_min_notional_and_increment():
    rules = {"min_notional": 10.0, "min_amount": 0.001, "amount_step": 0.001}
    validate_trading_rules(0.01, mid=1000.0, rules=rules)  # notional 10
    with pytest.raises(ValueError, match="notional"):
        validate_trading_rules(0.005, mid=1000.0, rules=rules)
    with pytest.raises(ValueError, match="amount"):
        validate_trading_rules(0.0005, mid=100_000.0, rules={"min_amount": 0.001})
    with pytest.raises(ValueError, match="increment|step"):
        validate_trading_rules(0.0015, mid=100_000.0, rules={"amount_step": 0.001})


def test_is_stale_price():
    assert is_stale_price(100.0, mid=101.5, threshold_pct=0.01) is True
    assert is_stale_price(100.0, mid=100.5, threshold_pct=0.01) is False
    assert is_stale_price(100.0, mid=0.0, threshold_pct=0.01) is False
