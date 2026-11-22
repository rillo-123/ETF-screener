"""Kronos probabilities are checked against a tradable next-open target."""

import pandas as pd

from ETF_screener.kronos_outcomes import realized_outcome, target_price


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
    assert realized_outcome(frame, 0, 15, 1)["hit"] == 0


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
