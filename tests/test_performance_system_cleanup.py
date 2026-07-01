"""SYSTEM_CLEANUP infra-close handling in the performance aggregator.

Bug history (opus_brain_review.md S4): a Hummingbot `SYSTEM_CLEANUP` reaper
force-closed a trend-aligned position at breakeven and the terminated record
reported Net PnL $0.00 / Volume $0.00. Counted as a normal closed trade, that
$0 close is a non-win that silently drags down the win rate and pollutes
trade-outcome stats. An infra force-close is NOT a trade decision outcome; it
must be excluded from win-rate grading and surfaced as an infra alert instead.
"""

from __future__ import annotations

from condor.trading_agent.performance import _build_perf_from_rows, _executor_row


def _row(close_type: str, pnl: float, status: str = "TERMINATED") -> dict:
    return _executor_row(
        {
            "id": f"ex_{close_type}_{pnl}",
            "status": status,
            "close_type": close_type,
            "net_pnl_quote": pnl,
            "filled_amount_quote": 100.0,
            "controller_id": "opus_btc_perp_brain_2",
            "config": {"entry_price": 64000, "total_amount_quote": 30},
            "current_price": 64000,
        }
    )


def test_system_cleanup_excluded_from_win_rate():
    rows = [
        _row("STOP_LOSS", -5.0),       # a real loss
        _row("TAKE_PROFIT", 10.0),     # a real win
        _row("SYSTEM_CLEANUP", 0.0),   # infra force-close, not a trade outcome
    ]
    perf = _build_perf_from_rows("opus_btc_perp_brain_2", rows)

    # Win rate graded over real outcomes only: 1 win / 2 graded = 0.5,
    # NOT 1/3 (which is what counting the $0 cleanup as a loss would give).
    assert perf.win_rate == 0.5
    assert perf.system_cleanup_count == 1


def test_system_cleanup_flagged_on_row():
    row = _row("SYSTEM_CLEANUP", 0.0)
    assert row["is_infra_close"] is True
    normal = _row("TAKE_PROFIT", 10.0)
    assert normal["is_infra_close"] is False


def test_close_type_int_form_is_normalized():
    # API can serialize close_type as the enum's str("CloseType.SYSTEM_CLEANUP").
    row = _executor_row(
        {
            "id": "ex1",
            "status": "TERMINATED",
            "close_type": "CloseType.SYSTEM_CLEANUP",
            "net_pnl_quote": 0.0,
            "config": {"entry_price": 64000},
            "current_price": 64000,
        }
    )
    assert row["is_infra_close"] is True


def test_no_cleanup_leaves_win_rate_intact():
    rows = [_row("STOP_LOSS", -5.0), _row("TAKE_PROFIT", 10.0)]
    perf = _build_perf_from_rows("a", rows)
    assert perf.win_rate == 0.5
    assert perf.system_cleanup_count == 0


def test_all_cleanups_yield_zero_graded_win_rate_not_crash():
    rows = [_row("SYSTEM_CLEANUP", 0.0), _row("SYSTEM_CLEANUP", 0.0)]
    perf = _build_perf_from_rows("a", rows)
    assert perf.win_rate == 0.0
    assert perf.system_cleanup_count == 2
    assert perf.closed_count == 2
