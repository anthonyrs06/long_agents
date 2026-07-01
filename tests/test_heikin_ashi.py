"""Heikin Ashi transform — fixtures mirror frontend/src/lib/heikinAshi.test.ts

The TS and Python implementations must produce identical values so the chart
never disagrees with what an HA-configured agent reasons on.
"""

from condor.trading_agent.indicators import heikin_ashi


def test_empty_input():
    assert heikin_ashi([], [], [], []) == ([], [], [], [])


def test_first_bar_seeding():
    ha_o, ha_h, ha_l, ha_c = heikin_ashi([100], [110], [90], [104])
    assert ha_o[0] == (100 + 104) / 2  # 102
    assert ha_c[0] == (100 + 110 + 90 + 104) / 4  # 101
    assert ha_h[0] == 110  # max(high, haOpen, haClose)
    assert ha_l[0] == 90  # min(low, haOpen, haClose)


def test_three_bar_hand_computed_sequence():
    # Same fixture as heikinAshi.test.ts "matches a hand-computed 3-bar sequence"
    opens = [10, 11, 13]
    highs = [12, 14, 15]
    lows = [9, 10, 12]
    closes = [11, 13, 14]
    ha_o, ha_h, ha_l, ha_c = heikin_ashi(opens, highs, lows, closes)

    # Bar 1: haOpen=(10+11)/2=10.5, haClose=(10+12+9+11)/4=10.5
    assert abs(ha_o[0] - 10.5) < 1e-9
    assert abs(ha_c[0] - 10.5) < 1e-9
    assert abs(ha_h[0] - 12) < 1e-9
    assert abs(ha_l[0] - 9) < 1e-9

    # Bar 2: haOpen=(10.5+10.5)/2=10.5, haClose=(11+14+10+13)/4=12
    assert abs(ha_o[1] - 10.5) < 1e-9
    assert abs(ha_c[1] - 12) < 1e-9
    assert abs(ha_h[1] - 14) < 1e-9
    assert abs(ha_l[1] - 10) < 1e-9

    # Bar 3: haOpen=(10.5+12)/2=11.25, haClose=(13+15+12+14)/4=13.5
    assert abs(ha_o[2] - 11.25) < 1e-9
    assert abs(ha_c[2] - 13.5) < 1e-9
    assert abs(ha_h[2] - 15) < 1e-9
    assert abs(ha_l[2] - 11.25) < 1e-9  # min(12, 11.25, 13.5)


def test_uptrend_produces_green_flat_bottom_bars():
    opens = [100, 102, 104, 106]
    highs = [102, 104, 106, 108]
    lows = [100, 102, 104, 106]
    closes = [102, 104, 106, 108]
    ha_o, ha_h, ha_l, ha_c = heikin_ashi(opens, highs, lows, closes)
    for i in range(1, 4):
        assert ha_c[i] > ha_o[i]  # green
        assert abs(ha_l[i] - ha_o[i]) < 1e-9  # flat bottom


def test_input_not_mutated_and_lengths_match():
    opens, highs, lows, closes = [10.0, 11.0], [12.0, 14.0], [9.0, 10.0], [11.0, 13.0]
    snap = (list(opens), list(highs), list(lows), list(closes))
    result = heikin_ashi(opens, highs, lows, closes)
    assert (opens, highs, lows, closes) == snap
    assert all(len(series) == 2 for series in result)
