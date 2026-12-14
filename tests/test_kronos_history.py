"""Completed Kronos observations accumulate without duplicate imports."""

import json

import pandas as pd
import pytest

from ETF_screener.kronos_history import sync_history


def _saved_run(root, run_id, rows, **parameters):
    directory = root / run_id
    directory.mkdir(parents=True)
    pd.DataFrame(rows).to_csv(directory / "observations.csv", index=False)
    (directory / "summary.json").write_text(
        json.dumps({
            "scored": len(rows), "method_version": 3,
            "parameters": {"universe": "nasdaq", "paths": 8, **parameters},
            "candidate_selection": {"eligible_count": 84},
        }),
        encoding="utf-8",
    )
    return directory


def test_history_imports_all_saved_sources_once_and_preserves_old_runs(tmp_path):
    automatic = tmp_path / "automated-runs"
    dashboard = tmp_path / "dashboard-runs"
    follow = tmp_path / "follow-through-runs"
    _saved_run(automatic, "run1", [
        {"ticker": "AAPL", "signal_date": "2026-11-27", "raw_profit_score": 0.25},
        {"ticker": "MSFT", "signal_date": "2026-11-27", "raw_profit_score": 0.5},
    ], max_20d_return_pct=20)
    _saved_run(dashboard, "run2", [
        {"ticker": "AAPL", "signal_date": "2026-11-28", "raw_profit_score": 0.125},
    ])
    _saved_run(follow, "run4", [
        {"ticker": "DMRA", "signal_date": "2026-11-28", "raw_score": 0.75,
         "candidate_recent_gain_pct": 12.5},
    ], recent_gain_days=20, min_recent_gain_pct=10, max_price=50,
        max_20d_return_pct=1000, profit_pct=5, days=10)
    history = tmp_path / "history.parquet"
    roots = (automatic, dashboard, follow)

    assert sync_history(history, roots) == (3, 4)
    frame = pd.read_parquet(history)
    assert set(frame.run_source) == {"automated-runs", "dashboard-runs", "follow-through-runs"}
    assert frame.loc[frame.run_id == "run1", "setting_max_20d_return_pct"].iloc[0] == 20
    follow_row = frame.loc[frame.run_id == "run4"].iloc[0]
    assert follow_row["setting_recent_gain_days"] == 20
    assert follow_row["setting_min_recent_gain_pct"] == 10
    assert follow_row["setting_max_price"] == 50
    assert follow_row["candidate_recent_gain_pct"] == 12.5
    assert frame.run_completed_at_utc.notna().all()
    assert sync_history(history, roots) == (0, 4)

    (automatic / "run1" / "observations.csv").unlink()
    _saved_run(automatic, "run3", [
        {"ticker": "TTWO", "signal_date": "2026-11-30", "raw_profit_score": 0.375,
         "profit_probability": 0.4},
    ], max_20d_return_pct=15)
    assert sync_history(history, roots) == (1, 5)
    frame = pd.read_parquet(history)
    assert set(frame.run_id) == {"run1", "run2", "run3", "run4"}
    assert frame.loc[frame.run_id == "run3", "profit_probability"].iloc[0] == 0.4


def test_bad_run_cannot_replace_existing_history(tmp_path):
    root = tmp_path / "automated-runs"
    directory = _saved_run(root, "run1", [
        {"ticker": "AAPL", "signal_date": "2026-11-27", "raw_profit_score": 0.25},
    ])
    history = tmp_path / "history.parquet"
    assert sync_history(history, (root,)) == (1, 1)
    (directory / "observations.csv").write_text(
        "ticker,signal_date,raw_profit_score\nAAPL,2026-11-27,0.25\nMSFT,2026-11-27,0.5\n",
        encoding="utf-8",
    )
    _saved_run(root, "run2", [
        {"ticker": "TTWO", "signal_date": "2026-11-30", "raw_profit_score": 0.375},
    ])
    (root / "run2" / "summary.json").write_text('{"scored": 2}', encoding="utf-8")
    with pytest.raises(ValueError, match="count mismatch"):
        sync_history(history, (root,))
    assert len(pd.read_parquet(history)) == 1


def test_history_accepts_published_subset_of_scored_candidates(tmp_path):
    root = tmp_path / "automated-runs"
    directory = _saved_run(root, "run1", [
        {"ticker": "AAPL", "signal_date": "2026-12-10", "raw_score": 0.5},
    ])
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    summary.update({"scored": 76, "published": 1})
    (directory / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    assert sync_history(tmp_path / "history.parquet", (root,)) == (1, 1)
