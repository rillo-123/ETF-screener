from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from scripts import validate_continuation_nasdaq as validation


def test_experiment_parameters_are_frozen() -> None:
    assert validation.SCOPE == "nasdaq"
    assert validation.TARGET_RETURN_PCT == 15.0
    assert validation.HORIZON_SESSIONS == 30
    assert set(validation.FROZEN_STRATEGIES) == {"permissive", "selected"}
    assert "threshold" not in validation.__dict__


def test_signed_off_strategy_hashes_are_unchanged() -> None:
    loaded = validation.load_frozen_strategies()
    assert set(loaded) == {"permissive", "selected"}


def test_changed_strategy_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    changed = tmp_path / "changed.dslx"
    changed.write_text("strategy changed", encoding="utf-8")
    monkeypatch.setattr(
        validation,
        "FROZEN_STRATEGIES",
        {"selected": {"path": changed, "sha256": "0" * 64}},
    )
    with pytest.raises(RuntimeError, match="Frozen selected strategy changed"):
        validation.load_frozen_strategies()


def test_independent_summary_reconciles_and_reports_uncertainty() -> None:
    frame = pd.DataFrame(
        {
            "ticker": ["AAA", "AAA", "BBB", "CCC"],
            "outcome": ["success", "failure", "success", "unresolved"],
            "days_to_target": [4, pd.NA, 8, pd.NA],
        }
    )
    summary = validation.independent_summary(frame)
    assert summary["raw_matches"] == 4
    assert summary["resolved_outcomes"] == 3
    assert summary["successful_outcomes"] == 2
    assert summary["failed_outcomes"] == 1
    assert summary["unresolved_outcomes"] == 1
    assert summary["success_failure_quotient_pct"] == 200.0
    assert summary["median_days_to_target"] == 6.0
    assert summary["wilson_95_pct"] == (20.77, 93.85)


def test_ticker_concentration_accounts_for_every_match() -> None:
    frame = pd.DataFrame(
        {
            "ticker": ["AAA", "AAA", "BBB"],
            "outcome": ["success", "failure", "unresolved"],
        }
    )
    result = validation.ticker_concentration(frame)
    assert int(result["raw_matches"].sum()) == len(frame)
    assert result.iloc[0]["ticker"] == "AAA"
    assert result.iloc[0]["match_share_pct"] == 66.67


def test_transport_conclusion_requires_both_views_and_a_broad_sample() -> None:
    results = {
        "permissive": {
            "independent": {"hit_rate_pct": 38.0},
            "normal_traversal": {"hit_rate_pct": 39.0},
        },
        "selected": {
            "independent": {
                "hit_rate_pct": 51.0,
                "resolved_outcomes": 1000,
                "matching_tickers": 200,
            },
            "normal_traversal": {"hit_rate_pct": 52.0},
        },
    }
    conclusion = validation.transport_conclusion(results)
    assert conclusion["assessment"] == "supportive"
    assert conclusion["independent_hit_rate_gain_percentage_points"] == 13.0
    assert conclusion["normal_traversal_hit_rate_gain_percentage_points"] == 13.0
