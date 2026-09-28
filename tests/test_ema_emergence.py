import numpy as np
import pandas as pd

from ETF_screener.ema_emergence import (
    build_emergence_dataset,
    find_emergence_journeys,
    normal_traversal,
    select_candidate,
)


def _ha_frame(high, low):
    high_values = np.asarray(high, dtype=float)
    low_values = np.asarray(low, dtype=float)
    return pd.DataFrame({"high": high_values, "low": low_values})


def test_journey_restarts_below_and_uses_first_full_candle_above_channel():
    frame = _ha_frame(
        high=[10, 10, 7, 5.5, 9, 12, 14],
        low=[8, 8, 6, 5, 7, 10, 13],
    )

    journeys = find_emergence_journeys(frame, period=2)

    assert journeys == [(3, 6)]


def test_future_mutation_does_not_change_an_already_completed_journey():
    frame = _ha_frame(
        high=[10, 10, 7, 5.5, 9, 12, 14, 15],
        low=[8, 8, 6, 5, 7, 10, 13, 14],
    )
    changed = frame.copy()
    changed.loc[7, ["high", "low"]] = [1000, 900]

    assert find_emergence_journeys(frame, period=2)[0] == (3, 6)
    assert find_emergence_journeys(changed, period=2)[0] == (3, 6)


def _raw_emergence_frame() -> pd.DataFrame:
    sessions = 80
    dates = pd.bdate_range("2025-01-01", periods=sessions)
    close = np.linspace(100, 110, sessions)
    close[25:31] = [94, 93, 94, 97, 103, 108]
    close[31:] = np.linspace(108, 125, sessions - 31)
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + 0.2
    low = np.minimum(open_, close) - 0.2
    return pd.DataFrame(
        {
            "date": dates,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": np.full(sessions, 1_000_000.0),
        }
    )


def test_dataset_labels_fixed_target_from_completion_close():
    dataset = build_emergence_dataset(
        "TEST.ST",
        _raw_emergence_frame(),
        target_return_pct=5.0,
        horizon_sessions=30,
        history_years=None,
        frame_is_prepared=True,
    )

    assert not dataset.empty
    resolved = dataset.loc[dataset["outcome"] != "unresolved"]
    assert (resolved["horizon_sessions"] == 30).all()
    assert (resolved["target_return_pct"] == 5.0).all()
    assert (
        pd.to_datetime(dataset["entry_date"]) >= pd.to_datetime(dataset["start_date"])
    ).all()


def test_candidates_and_traversal_are_deterministic():
    frame = pd.DataFrame(
        [
            {
                "ticker": "AAA.ST",
                "entry_endpoint": 10,
                "journey_sessions": 2,
                "completion_green": True,
                "green_share": 1.0,
                "up_close_share": 1.0,
                "completion_volume_ratio_20": 1.2,
                "outcome": "success",
                "target_endpoint": 15,
                "minimum_close_endpoint": 11,
            },
            {
                "ticker": "AAA.ST",
                "entry_endpoint": 12,
                "journey_sessions": 5,
                "completion_green": False,
                "green_share": 0.5,
                "up_close_share": 0.5,
                "completion_volume_ratio_20": 0.8,
                "outcome": "failure",
                "target_endpoint": pd.NA,
                "minimum_close_endpoint": 18,
            },
            {
                "ticker": "AAA.ST",
                "entry_endpoint": 16,
                "journey_sessions": 9,
                "completion_green": True,
                "green_share": 0.8,
                "up_close_share": 0.8,
                "completion_volume_ratio_20": 1.1,
                "outcome": "failure",
                "target_endpoint": pd.NA,
                "minimum_close_endpoint": 20,
            },
        ]
    )

    assert select_candidate(frame, "duration_1_3")["entry_endpoint"].tolist() == [10]
    assert normal_traversal(frame)["entry_endpoint"].tolist() == [10, 16]
