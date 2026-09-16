"""Regression checks for the frozen DSLX target-window evaluator."""

import importlib.util
from pathlib import Path
import sys

import pandas as pd

SCRIPTS_DIR = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
spec = importlib.util.spec_from_file_location(
    "dslx_target_research", SCRIPTS_DIR / "rate_dslx_target.py"
)
target_research = importlib.util.module_from_spec(spec)
spec.loader.exec_module(target_research)


def _prices(count=35):
    return pd.DataFrame(
        {
            "Date": pd.bdate_range("2026-01-01", periods=count),
            "Open": [100.0] * count,
            "High": [110.0] * count,
            "Close": [100.0] * count,
        }
    )


def test_target_outcome_uses_exact_trading_session_horizon():
    frame = _prices()
    frame.loc[30, "High"] = 126.0

    outcome = target_research.target_outcome(frame, entry_index=1, horizon_sessions=30)

    assert outcome["complete"] is True
    assert outcome["deadline"] == str(frame.Date.iloc[30].date())
    assert outcome["intraday_net25"] is True
    assert outcome["first_hit_session"] == 30


def test_target_outcome_marks_truncated_future_window_incomplete():
    outcome = target_research.target_outcome(
        _prices(), entry_index=10, horizon_sessions=30
    )

    assert outcome["complete"] is False
    assert outcome["deadline"] is None


def test_target_outcome_respects_written_exit_before_later_target():
    frame = _prices()
    frame.loc[6, "High"] = 126.0

    outcome = target_research.target_outcome(
        frame,
        entry_index=1,
        exit_date=frame.Date.iloc[5],
        horizon_sessions=30,
    )

    assert outcome["complete"] is True
    assert outcome["intraday_net25"] is False
