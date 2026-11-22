"""Kronos probabilities are checked against a tradable next-open target."""

import pandas as pd

from ETF_screener.kronos_outcomes import (
    net_return_pct,
    path_scores,
    realized_outcome,
    target_price,
)


def test_next_open_target_includes_round_trip_friction():
    dates = pd.bdate_range("2026-01-05", periods=4)
    entry = 100.0
    target = target_price(entry, 15)
    frame = pd.DataFrame(
        {
            "Date": dates,
            "Open": [90, entry, 101, 102],
            "High": [91, target - 0.01, target + 0.01, 103],
            "Close": [90, 100, 101, 102],
        }
    )
    result = realized_outcome(frame, 0, 15, 2)
    assert result["complete"] and result["hit"] == 1
    assert result["first_hit_day"] == 2
    assert result["entry_date"] == "2026-01-06"
    assert result["profit_at_deadline"] == 1
    assert realized_outcome(frame, 0, 15, 1)["hit"] == 0
    assert net_return_pct(100, 100) < 0


def test_deadline_profit_is_distinct_from_earlier_target_touch():
    frame = pd.DataFrame(
        {
            "Date": pd.bdate_range("2026-01-05", periods=3),
            "Open": [100, 100, 99],
            "High": [101, 120, 101],
            "Close": [100, 110, 95],
        }
    )
    result = realized_outcome(frame, 0, 15, 2)
    assert result["hit"] == 1
    assert result["profit_at_deadline"] == 0
    assert result["net_return_at_deadline_pct"] < 0


def test_path_profit_and_target_scores_are_separate():
    paths = [
        pd.DataFrame({"open": [100, 99], "high": [120, 100], "close": [110, 95]}),
        pd.DataFrame({"open": [100, 101], "high": [102, 110], "close": [101, 105]}),
    ]
    assert path_scores(paths, 15) == (0.5, 0.5)


def test_scale_break_in_future_window_is_not_counted_as_success():
    frame = pd.DataFrame(
        {
            "Date": pd.bdate_range("2026-01-05", periods=3),
            "Open": [20, 20, 400],
            "High": [21, 21, 410],
            "Close": [20, 20, 400],
        }
    )
    assert realized_outcome(frame, 0, 15, 2)["complete"] is False


def test_single_bad_future_high_is_not_counted_as_success():
    frame = pd.DataFrame(
        {
            "Date": pd.bdate_range("2026-01-05", periods=3),
            "Open": [20, 20, 20],
            "High": [21, 21, 200],
            "Close": [20, 20, 20],
        }
    )
    assert realized_outcome(frame, 0, 15, 2)["complete"] is False
