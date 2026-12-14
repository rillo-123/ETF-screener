from datetime import date

import pandas as pd

from ETF_screener.renko_bottoms import Brick, build_bricks, find_bottom


def brick_path(levels):
    result = []
    for index, level in enumerate(levels):
        prior = levels[index - 1] if index else 0
        result.append(Brick(index, f"2026-11-{index + 1:02d}", level, float(100 + level), 1 if level > prior else -1))
    return result


def test_renko_requires_full_brick_and_two_brick_reversal():
    prices = pd.DataFrame({
        "Date": pd.date_range("2026-11-01", periods=5),
        "Close": [100, 99.5, 102, 101, 99],
    })
    bricks = build_bricks(prices, 1)
    assert [brick.level for brick in bricks] == [1, 0, -1]
    assert [brick.direction for brick in bricks] == [1, -1, -1]


def test_detects_double_triple_and_breakout():
    double = brick_path([-1, -2, -3, -2, -1, 0, -1, -2, -3, -2, -1, 0])
    assert find_bottom(double, tolerance=0)["pattern"] == "double"
    assert find_bottom(double, tolerance=0, breakout=True) is None
    triple = double + brick_path([-1, -2, -3, -2, -1, 0])
    # Give the added bricks consecutive dates and indices.
    triple = [Brick(i, f"2026-11-{i + 1:02d}", b.level, b.close, b.direction)
              for i, b in enumerate(triple)]
    assert find_bottom(triple, tolerance=0)["pattern"] == "triple"
    breakout = double + [Brick(12, "2026-11-13", 1, 101, 1)]
    assert find_bottom(breakout, tolerance=0, breakout=True)["stage"] == "breakout"


def test_rejects_shallow_bounce_and_broken_low():
    shallow = brick_path([-1, -2, -1, -2, -1])
    assert find_bottom(shallow, min_bounce=2, min_up_bricks=1) is None
    broken = brick_path([-1, -2, -3, -2, -1, 0, -1, -2, -3, -2, -3, -4])
    assert find_bottom(broken, tolerance=0, min_up_bricks=1) is None


def test_requires_three_uninterrupted_up_bricks_and_recent_bottom():
    two_up = brick_path([-1, -2, -3, -2, -1, 0, -1, -2, -3, -2, -1])
    assert find_bottom(two_up, tolerance=0) is None
    three_up = two_up + [Brick(11, "2026-11-12", 0, 100, 1)]
    assert find_bottom(three_up, tolerance=0, as_of_date=date(2026, 11, 20), max_bottom_age_days=10) is None
    assert find_bottom(three_up, tolerance=0, as_of_date=date(2026, 11, 20), max_bottom_age_days=12)["up_bricks"] == 3
    interrupted = three_up + [Brick(12, "2026-11-13", -1, 99, -1)]
    assert find_bottom(interrupted, tolerance=0) is None
