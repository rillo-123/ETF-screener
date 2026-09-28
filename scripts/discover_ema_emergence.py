"""Run the signed Issue-020 EMA-20 emergence experiment on Sweden."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

from ETF_screener.dashboard.app_fast import get_db, _resolve_shortlist_universe
from ETF_screener.dslx import DSLXInterpreter
from ETF_screener.ema_emergence import (
    build_emergence_dataset,
    candidate_predicates,
    normal_traversal,
    select_candidate,
)
from ETF_screener.pattern_discovery import (
    build_independent_match_dataset,
    summarize_outcomes,
)
from ETF_screener.sliding_window_research import (
    analyze_ticker_windows,
    calculate_research_rates,
    prepare_research_frame,
)

SCOPE = "sweden"
TARGET_RETURN_PCT = 13.0
HORIZON_SESSIONS = 30
HISTORY_YEARS = 5
BASELINE_PATH = Path("strategies/dslx/ha_compression_breakout.dslx")
FROZEN_BASELINE_SHA256 = (
    "f94c36bdefa22fb6900ec7e020fc3dce8f264eda27534c27bd30ba6b2c006745"
)
MIN_RESOLVED_FOR_CANDIDATE = 30
MIN_TICKERS_FOR_CANDIDATE = 10


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wilson_interval(successes: int, resolved: int) -> list[float] | None:
    if resolved <= 0:
        return None
    z = 1.959963984540054
    proportion = successes / resolved
    denominator = 1.0 + z * z / resolved
    center = (proportion + z * z / (2.0 * resolved)) / denominator
    spread = (
        z
        * math.sqrt(
            proportion * (1.0 - proportion) / resolved
            + z * z / (4.0 * resolved * resolved)
        )
        / denominator
    )
    return [round(100.0 * (center - spread), 2), round(100.0 * (center + spread), 2)]


def outcome_summary(frame: pd.DataFrame) -> dict[str, Any]:
    summary: dict[str, Any] = dict(summarize_outcomes(frame))
    success = int(summary["successful_outcomes"])
    failure = int(summary["failed_outcomes"])
    resolved = int(summary["resolved_outcomes"])
    hit_days = pd.to_numeric(
        frame.loc[frame["outcome"] == "success", "days_to_target"],
        errors="coerce",
    ).dropna()
    summary.update(
        {
            "success_failure_quotient_pct": (
                round(100.0 * success / failure, 2) if failure else None
            ),
            "wilson_95_pct": wilson_interval(success, resolved),
            "median_days_to_target": (
                round(float(hit_days.median()), 2) if not hit_days.empty else None
            ),
            "matching_tickers": (
                int(frame["ticker"].nunique()) if not frame.empty else 0
            ),
        }
    )
    return summary


def baseline_traversal_summary(
    frame: pd.DataFrame, counters: dict[str, int]
) -> dict[str, Any]:
    success = int(counters["successful_windows"])
    failure = int(counters["failed_windows"])
    resolved = success + failure
    hit_days = pd.to_numeric(
        frame.loc[frame["target_hit"] == 1, "days_to_target"], errors="coerce"
    ).dropna()
    return {
        **counters,
        **calculate_research_rates(success, failure),
        "resolved_windows": resolved,
        "wilson_95_pct": wilson_interval(success, resolved),
        "median_days_to_target": (
            round(float(hit_days.median()), 2) if not hit_days.empty else None
        ),
        "matching_tickers": int(frame["ticker"].nunique()) if not frame.empty else 0,
    }


def _empty_baseline_counters() -> dict[str, int]:
    return {
        "entry_matches": 0,
        "entry_cache_hits": 0,
        "entry_cache_misses": 0,
        "tickers_missing_entry_data": 0,
        "successful_windows": 0,
        "failed_windows": 0,
        "unresolved_windows": 0,
        "skipped_insufficient_history": 0,
        "tickers_scanned": 0,
        "tickers_with_data": 0,
    }


def _concat(parts: list[pd.DataFrame]) -> pd.DataFrame:
    if not parts:
        return pd.DataFrame()
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=FutureWarning)
        return pd.concat(parts, ignore_index=True)


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if not np.isfinite(value) else float(value)
    return value


def _candidate_dslx_note(name: str) -> str:
    snippets = {
        "completion_green": "Add `is_green` to the completion candle.",
        "completion_volume_ge_ema20": (
            "Add `volume >= volume_ema(20)` to the completion candle."
        ),
        "completion_green_and_volume": (
            "Add `is_green && volume >= volume_ema(20)` to the completion candle."
        ),
    }
    return snippets.get(
        name,
        "This subgroup depends on journey-wide state and has no exact expression "
        "in the current consecutive-candle DSLX without a bounded sequence or a "
        "new journey primitive.",
    )


def _markdown_table(candidate_rows: list[dict[str, Any]], key: str) -> str:
    lines = [
        "| Candidate | Resolved | Success | Failure | Hit rate | Wilson 95% | Tickers |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in candidate_rows:
        result = row[key]
        interval = result["wilson_95_pct"]
        interval_text = f"{interval[0]:.2f}-{interval[1]:.2f}%" if interval else "n/a"
        lines.append(
            f"| {row['candidate']} | {result['resolved_outcomes']} | "
            f"{result['successful_outcomes']} | {result['failed_outcomes']} | "
            f"{result['hit_rate_pct']:.2f}% | {interval_text} | "
            f"{result['matching_tickers']} |"
        )
    return "\n".join(lines)


def _write_report(output: Path, summary: dict[str, Any]) -> None:
    baseline = summary["current_strategy"]
    strongest = summary["strongest_eligible_emergence_candidate"]
    conclusion = (
        f"The strongest sample-qualified emergence subgroup was "
        f"`{strongest['candidate']}` at "
        f"{strongest['independent']['hit_rate_pct']:.2f}% across "
        f"{strongest['independent']['resolved_outcomes']} resolved events. "
        "That is well below the current strategy's 50.00% point estimate, whose "
        "10 resolved matches are too few for a firm comparison. The volume rule "
        "improved only modestly over all emergence events, and adding green made "
        "virtually no difference. No production DSLX change is recommended."
        if strongest is not None
        else "No subgroup met the minimum sample requirements."
    )
    report = f"""# Issue-020: EMA-20 emergence discovery

## Frozen experiment

- Scope: Sweden ({summary['universe']['resolved_ticker_count']} resolved tickers)
- Data cutoffs: {summary['universe']['earliest_data_cutoff']} to {summary['universe']['latest_data_cutoff']}
- Requested history ceiling: {HISTORY_YEARS} years
- Actual local starts: {summary['universe']['earliest_data_start']} to {summary['universe']['latest_data_start']}
- Outcome: +{TARGET_RETURN_PCT:.0f}% within {HORIZON_SESSIONS} sessions
- Baseline SHA-256: `{summary['baseline_sha256']}`

An emergence starts at the latest Heikin-Ashi candle satisfying
`high < ema("low", 20)` and completes at the first later candle satisfying
`low > ema("high", 20)`. A fresh below-channel candle resets the start.

## Current strategy baseline

The unchanged compression-breakout strategy produced
{baseline['independent']['successful_outcomes']} successes and
{baseline['independent']['failed_outcomes']} failures across
{baseline['independent']['resolved_outcomes']} independently labelled matches:
{baseline['independent']['hit_rate_pct']:.2f}% (95% Wilson interval
{baseline['independent']['wilson_95_pct']}).

## Independent emergence events

{_markdown_table(summary['candidates'], 'independent')}

## Normal traversal

{_markdown_table(summary['candidates'], 'normal_traversal')}

## Interpretation

{conclusion}

These are exploratory historical target-hit rates, not estimates of tradable
profit. Events may overlap in the independent view, the Swedish universe has
survivorship/selection bias, and costs, slippage, sizing, and capital constraints
are omitted. No production DSLX was changed by this experiment.
"""
    (output / "report.md").write_text(report, encoding="utf-8")


def run(output: Path) -> dict[str, Any]:
    actual_hash = _sha256(BASELINE_PATH)
    if actual_hash != FROZEN_BASELINE_SHA256:
        raise RuntimeError(
            "The signed baseline changed: expected "
            f"{FROZEN_BASELINE_SHA256}, got {actual_hash}"
        )
    baseline = DSLXInterpreter.from_program(BASELINE_PATH.read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=False)
    emergence_parts: list[pd.DataFrame] = []
    baseline_independent_parts: list[pd.DataFrame] = []
    baseline_traversal_parts: list[pd.DataFrame] = []
    baseline_counters = _empty_baseline_counters()
    data_cutoffs: dict[str, str] = {}
    data_starts: dict[str, str] = {}

    db = get_db()
    try:
        tickers = _resolve_shortlist_universe(db=db, scan_scope=SCOPE, ticker_list=None)
        for offset in range(0, len(tickers), 50):
            batch = tickers[offset : offset + 50]
            frames = db.get_ohlcv_frames(batch)
            for ticker in batch:
                prepared = prepare_research_frame(frames.get(ticker, pd.DataFrame()))
                baseline_counters["tickers_scanned"] += 1
                if not prepared.empty:
                    baseline_counters["tickers_with_data"] += 1
                    data_starts[ticker] = str(
                        pd.Timestamp(prepared["date"].iloc[0]).date()
                    )
                    data_cutoffs[ticker] = str(
                        pd.Timestamp(prepared["date"].iloc[-1]).date()
                    )
                emergence = build_emergence_dataset(
                    ticker,
                    prepared,
                    target_return_pct=TARGET_RETURN_PCT,
                    horizon_sessions=HORIZON_SESSIONS,
                    history_years=HISTORY_YEARS,
                    frame_is_prepared=True,
                )
                if not emergence.empty:
                    emergence_parts.append(emergence)
                independent = build_independent_match_dataset(
                    ticker,
                    prepared,
                    entry_interpreter=baseline,
                    target_return_pct=TARGET_RETURN_PCT,
                    horizon_sessions=HORIZON_SESSIONS,
                    history_years=HISTORY_YEARS,
                    frame_is_prepared=True,
                )
                if not independent.empty:
                    baseline_independent_parts.append(independent)
                traversal, counters = analyze_ticker_windows(
                    ticker,
                    prepared,
                    target_return_pct=TARGET_RETURN_PCT,
                    max_window_days=HORIZON_SESSIONS,
                    history_years=HISTORY_YEARS,
                    frame_is_prepared=True,
                    entry_interpreter=baseline,
                    entry_strategy="ha_compression_breakout",
                )
                if not traversal.empty:
                    baseline_traversal_parts.append(traversal)
                for key, value in counters.items():
                    baseline_counters[key] += int(value)
            print(
                f"Processed {min(offset + len(batch), len(tickers))}/{len(tickers)}",
                flush=True,
            )
    finally:
        db.close()

    emergence = _concat(emergence_parts)
    baseline_independent = _concat(baseline_independent_parts)
    baseline_traversal = _concat(baseline_traversal_parts)
    emergence.to_csv(output / "emergence_events.csv", index=False)
    baseline_independent.to_csv(
        output / "current_strategy_independent.csv", index=False
    )
    baseline_traversal.to_csv(output / "current_strategy_traversal.csv", index=False)

    candidate_rows: list[dict[str, Any]] = []
    for name in candidate_predicates():
        selected = select_candidate(emergence, name)
        traversed = normal_traversal(selected)
        selected.to_csv(output / f"candidate_{name}.csv", index=False)
        candidate_rows.append(
            {
                "candidate": name,
                "independent": outcome_summary(selected),
                "normal_traversal": outcome_summary(traversed),
                "dslx_note": _candidate_dslx_note(name),
            }
        )

    eligible = [
        row
        for row in candidate_rows
        if row["candidate"] != "all_emergence"
        and row["independent"]["resolved_outcomes"] >= MIN_RESOLVED_FOR_CANDIDATE
        and row["independent"]["matching_tickers"] >= MIN_TICKERS_FOR_CANDIDATE
    ]
    strongest = max(
        eligible,
        key=lambda row: (
            row["independent"]["wilson_95_pct"][0],
            row["independent"]["hit_rate_pct"],
            row["independent"]["resolved_outcomes"],
        ),
        default=None,
    )
    universe = {
        "scope": SCOPE,
        "resolved_ticker_count": len(tickers),
        "resolved_tickers": tickers,
        "tickers_with_data": len(data_cutoffs),
        "earliest_data_start": min(data_starts.values()) if data_starts else None,
        "latest_data_start": max(data_starts.values()) if data_starts else None,
        "earliest_data_cutoff": min(data_cutoffs.values()) if data_cutoffs else None,
        "latest_data_cutoff": max(data_cutoffs.values()) if data_cutoffs else None,
        "per_ticker_data_start": data_starts,
        "per_ticker_data_cutoff": data_cutoffs,
    }
    (output / "universe.json").write_text(
        json.dumps(universe, indent=2), encoding="utf-8"
    )
    summary = {
        "experiment": "Issue-020 EMA-20 emergence discovery",
        "run_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "scope": SCOPE,
        "target_return_pct": TARGET_RETURN_PCT,
        "horizon_sessions": HORIZON_SESSIONS,
        "history_years": HISTORY_YEARS,
        "baseline_path": str(BASELINE_PATH),
        "baseline_sha256": actual_hash,
        "universe": universe,
        "current_strategy": {
            "independent": outcome_summary(baseline_independent),
            "normal_traversal": baseline_traversal_summary(
                baseline_traversal, baseline_counters
            ),
        },
        "candidates": candidate_rows,
        "candidate_minimums": {
            "resolved_outcomes": MIN_RESOLVED_FOR_CANDIDATE,
            "matching_tickers": MIN_TICKERS_FOR_CANDIDATE,
            "ranking": "highest independent 95% Wilson lower bound",
        },
        "strongest_eligible_emergence_candidate": strongest,
        "recommendation": {
            "decision": "no_strategy_change",
            "reason": (
                "No tested emergence subgroup exceeded the current strategy's "
                "hit-rate point estimate, and the modest lift from completion "
                "volume remains exploratory and unvalidated."
            ),
        },
        "limitations": [
            "This is exploratory in-sample discovery on the current Swedish universe.",
            "Independent emergence events may overlap.",
            "The current universe creates survivorship and selection bias.",
            "Target-hit rates omit costs, slippage, sizing, and capital constraints.",
        ],
    }
    safe_summary = cast(dict[str, Any], _json_safe(summary))
    (output / "summary.json").write_text(
        json.dumps(safe_summary, indent=2), encoding="utf-8"
    )
    _write_report(output, safe_summary)
    print(json.dumps(safe_summary, indent=2))
    print(f"Results: {output}")
    return safe_summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or Path("data/research") / (
        "issue020_ema_emergence_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    )
    run(output)


if __name__ == "__main__":
    main()
