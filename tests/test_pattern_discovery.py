from pathlib import Path

import numpy as np
import pandas as pd

from ETF_screener.dslx import DSLXInterpreter
from ETF_screener.pattern_discovery import (
    CAUSAL_FEATURE_COLUMNS,
    build_independent_match_dataset,
    purged_chronological_split,
    summarize_outcomes,
)

ROOT = Path(__file__).parents[1]
BASELINE_PATH = ROOT / "strategies" / "dslx" / "ha_trend_continuation2.dslx"


def _entry_with_future(
    *, target_hit: bool, range_spread: float = 0.015
) -> tuple[pd.DataFrame, str]:
    sessions = 100
    index = np.arange(sessions)
    close = 100 * (1 + 0.01 * np.sin(index / 5))
    open_ = np.r_[close[0] * 0.999, close[:-1]]
    high = np.maximum(open_, close) * (1 + range_spread)
    low = np.minimum(open_, close) * (1 - range_spread)
    volume = np.full(sessions, 2_000_000.0)

    anchor = close[-4]
    close[-3] = anchor * 1.06
    open_[-3] = anchor * 0.995
    high[-3] = max(open_[-3], close[-3]) * 1.002
    low[-3] = min(open_[-3], close[-3]) * 0.998
    close[-2] = close[-3] * 1.08
    open_[-2] = close[-3]
    high[-2] = max(open_[-2], close[-2]) * 1.002
    low[-2] = min(open_[-2], close[-2]) * 0.998
    close[-1] = close[-2] * 1.03
    open_[-1] = close[-2]
    high[-1] = max(open_[-1], close[-1]) * 1.002
    low[-1] = min(open_[-1], close[-1]) * 0.998
    volume[-2:] = 3_000_000.0

    dates = pd.bdate_range("2025-01-01", periods=sessions + 30)
    entry_date = dates[sessions - 1].strftime("%Y-%m-%d")
    entry_close = close[-1]
    future_close = np.full(30, entry_close * 0.98)
    if target_hit:
        future_close[9:] = entry_close * 1.16
    future_open = future_close * 1.01
    frame = pd.DataFrame(
        {
            "Date": dates,
            "Open": np.r_[open_, future_open],
            "High": np.r_[high, np.maximum(future_open, future_close) * 1.002],
            "Low": np.r_[low, np.minimum(future_open, future_close) * 0.998],
            "Close": np.r_[close, future_close],
            "Volume": np.r_[volume, np.full(30, 1_000_000.0)],
        }
    )
    return frame, entry_date


def _baseline() -> DSLXInterpreter:
    return DSLXInterpreter.from_program(BASELINE_PATH.read_text(encoding="utf-8"))


def test_independent_dataset_keeps_short_history_and_labels_each_match():
    frame, entry_date = _entry_with_future(target_hit=True)
    dataset = build_independent_match_dataset(
        "TEST.ST", frame, entry_interpreter=_baseline()
    )
    row = dataset.loc[dataset["entry_date"] == entry_date].iloc[0]

    assert row["outcome"] == "success"
    assert row["days_to_target"] == 10
    assert pd.isna(row["ema200_slope_pct_50"])
    assert summarize_outcomes(dataset)["raw_matches"] == len(dataset)


def test_entry_features_are_unchanged_when_only_future_outcome_changes():
    success_frame, entry_date = _entry_with_future(target_hit=True)
    failure_frame, _ = _entry_with_future(target_hit=False)
    success = build_independent_match_dataset(
        "TEST.ST", success_frame, entry_interpreter=_baseline()
    ).set_index("entry_date")
    failure = build_independent_match_dataset(
        "TEST.ST", failure_frame, entry_interpreter=_baseline()
    ).set_index("entry_date")

    pd.testing.assert_series_equal(
        success.loc[entry_date, list(CAUSAL_FEATURE_COLUMNS)],
        failure.loc[entry_date, list(CAUSAL_FEATURE_COLUMNS)],
        check_names=False,
    )
    assert success.loc[entry_date, "outcome"] == "success"
    assert failure.loc[entry_date, "outcome"] == "failure"


def test_chronological_split_purges_overlapping_labels_and_unresolved_rows():
    dataset = pd.DataFrame(
        [
            {
                "entry_date": "2025-01-01",
                "outcome_end_date": "2025-01-31",
                "outcome": "failure",
            },
            {
                "entry_date": "2025-01-20",
                "outcome_end_date": "2025-02-20",
                "outcome": "success",
            },
            {
                "entry_date": "2025-02-01",
                "outcome_end_date": "2025-03-01",
                "outcome": "failure",
            },
            {
                "entry_date": "2025-03-01",
                "outcome_end_date": "2025-03-15",
                "outcome": "unresolved",
            },
        ]
    )

    split = purged_chronological_split(dataset, validation_start="2025-02-01")

    assert split.discovery["entry_date"].tolist() == ["2025-01-01"]
    assert split.purged["entry_date"].tolist() == ["2025-01-20"]
    assert split.validation["entry_date"].tolist() == ["2025-02-01"]


def test_selected_dslx_keeps_only_the_frozen_high_atr_pattern():
    baseline = _baseline()
    selected_path = ROOT / "strategies" / "dslx" / "ha_continuation_15_in_30.dslx"
    selected = DSLXInterpreter.from_program(selected_path.read_text(encoding="utf-8"))
    low_atr, _ = _entry_with_future(target_hit=True)
    high_atr, _ = _entry_with_future(target_hit=True, range_spread=0.025)
    endpoint = 99

    assert baseline.matches_entry(low_atr, endpoint=endpoint)
    assert not selected.matches_entry(low_atr, endpoint=endpoint)
    assert baseline.matches_entry(high_atr, endpoint=endpoint)
    assert selected.matches_entry(high_atr, endpoint=endpoint)
    assert selected.strategy.exit_struct == ()
