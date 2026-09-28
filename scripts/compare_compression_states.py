"""Run the signed Issue-021 four-way compression-state comparison."""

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

from ETF_screener.compression_states import (
    COMPRESSION_STATE_EXPRESSIONS,
    build_variant_source,
    restore_variant_to_control,
)
from ETF_screener.dashboard.app_fast import get_db, _resolve_shortlist_universe
from ETF_screener.dslx import DSLXInterpreter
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
MIN_RESOLVED_FOR_RECOMMENDATION = 30
MIN_TICKERS_FOR_RECOMMENDATION = 10


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _wilson(successes: int, resolved: int) -> list[float] | None:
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
    return [round(100 * (center - spread), 2), round(100 * (center + spread), 2)]


def _outcome_summary(frame: pd.DataFrame) -> dict[str, Any]:
    result: dict[str, Any] = dict(summarize_outcomes(frame))
    successes = int(result["successful_outcomes"])
    failures = int(result["failed_outcomes"])
    resolved = int(result["resolved_outcomes"])
    days = (
        pd.to_numeric(
            frame.loc[frame["outcome"] == "success", "days_to_target"],
            errors="coerce",
        ).dropna()
        if {"outcome", "days_to_target"}.issubset(frame.columns)
        else pd.Series(dtype=float)
    )
    result.update(
        {
            "success_failure_quotient_pct": (
                round(100 * successes / failures, 2) if failures else None
            ),
            "wilson_95_pct": _wilson(successes, resolved),
            "median_days_to_target": (
                round(float(days.median()), 2) if not days.empty else None
            ),
            "matching_tickers": (
                int(frame["ticker"].nunique()) if not frame.empty else 0
            ),
        }
    )
    return result


def _empty_counters() -> dict[str, int]:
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


def _traversal_summary(frame: pd.DataFrame, counters: dict[str, int]) -> dict[str, Any]:
    successes = counters["successful_windows"]
    failures = counters["failed_windows"]
    resolved = successes + failures
    days = (
        pd.to_numeric(
            frame.loc[frame["target_hit"] == 1, "days_to_target"], errors="coerce"
        ).dropna()
        if {"target_hit", "days_to_target"}.issubset(frame.columns)
        else pd.Series(dtype=float)
    )
    return {
        **counters,
        **calculate_research_rates(successes, failures),
        "resolved_windows": resolved,
        "wilson_95_pct": _wilson(successes, resolved),
        "median_days_to_target": (
            round(float(days.median()), 2) if not days.empty else None
        ),
        "matching_tickers": int(frame["ticker"].nunique()) if not frame.empty else 0,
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


def _entry_keys(frame: pd.DataFrame) -> set[tuple[str, str]]:
    if frame.empty:
        return set()
    return set(zip(frame["ticker"].astype(str), frame["entry_date"].astype(str)))


def _overlap(independent: dict[str, pd.DataFrame]) -> list[dict[str, Any]]:
    keys = {name: _entry_keys(frame) for name, frame in independent.items()}
    names = list(COMPRESSION_STATE_EXPRESSIONS)
    rows: list[dict[str, Any]] = []
    for left_index, left in enumerate(names):
        for right in names[left_index + 1 :]:
            intersection = keys[left] & keys[right]
            union = keys[left] | keys[right]
            rows.append(
                {
                    "left": left,
                    "right": right,
                    "left_entries": len(keys[left]),
                    "right_entries": len(keys[right]),
                    "shared_entries": len(intersection),
                    "left_only": len(keys[left] - keys[right]),
                    "right_only": len(keys[right] - keys[left]),
                    "jaccard_pct": (
                        round(100 * len(intersection) / len(union), 2) if union else 0.0
                    ),
                }
            )
    return rows


def _result_table(results: dict[str, Any], result_key: str) -> str:
    lines = [
        "| State | Resolved | Success | Failure | Hit rate | Wilson 95% | Tickers | Median days |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in COMPRESSION_STATE_EXPRESSIONS:
        item = results[name][result_key]
        resolved_key = (
            "resolved_outcomes" if result_key == "independent" else "resolved_windows"
        )
        success_key = (
            "successful_outcomes"
            if result_key == "independent"
            else "successful_windows"
        )
        failure_key = (
            "failed_outcomes" if result_key == "independent" else "failed_windows"
        )
        interval = item["wilson_95_pct"]
        interval_text = f"{interval[0]:.2f}-{interval[1]:.2f}%" if interval else "n/a"
        hit_rate = item["hit_rate_pct"]
        hit_rate_text = f"{hit_rate:.2f}%" if hit_rate is not None else "n/a"
        lines.append(
            f"| {name} | {item[resolved_key]} | {item[success_key]} | "
            f"{item[failure_key]} | {hit_rate_text} | "
            f"{interval_text} | {item['matching_tickers']} | "
            f"{item['median_days_to_target']} |"
        )
    return "\n".join(lines)


def _write_report(output: Path, summary: dict[str, Any]) -> None:
    recommendation = summary["recommendation"]
    report = f"""# Issue-021: Single-candle EMA-20 compression states

## Frozen comparison

- Scope: Sweden ({summary['universe']['resolved_ticker_count']} tickers)
- Outcome: +{TARGET_RETURN_PCT:.0f}% within {HORIZON_SESSIONS} sessions
- Requested history ceiling: {HISTORY_YEARS} years
- Actual local starts: {summary['universe']['earliest_data_start']} to {summary['universe']['latest_data_start']}
- Data cutoffs: {summary['universe']['earliest_data_cutoff']} to {summary['universe']['latest_data_cutoff']}
- Control SHA-256: `{summary['baseline_sha256']}`

Each state independently replaces only the compression candle's EMA expression.
There is no required progression through the states.

## Independent matches

{_result_table(summary['results'], 'independent')}

## Normal traversal

{_result_table(summary['results'], 'normal_traversal')}

## Entry overlap

The complete pairwise counts are in `overlap.csv`. The states are geometrically
distinct; any shared entry can occur only when inclusive boundary equality makes
two predicates true for the same compression candle.

## Conclusion

Decision: **{recommendation['decision']}**.

{recommendation['reason']}

This is exploratory research on a short current-universe cache, not evidence of
tradable profitability. It excludes costs, slippage, sizing, delistings, and
portfolio capital constraints. The production strategy remains unchanged.
"""
    (output / "report.md").write_text(report, encoding="utf-8")


def run(output: Path) -> dict[str, Any]:
    baseline_bytes = BASELINE_PATH.read_bytes()
    baseline_hash = _sha256_bytes(baseline_bytes)
    if baseline_hash != FROZEN_BASELINE_SHA256:
        raise RuntimeError(
            f"Frozen baseline changed: expected {FROZEN_BASELINE_SHA256}, "
            f"got {baseline_hash}"
        )
    baseline_source = baseline_bytes.decode("utf-8")
    sources = {
        name: build_variant_source(baseline_source, name)
        for name in COMPRESSION_STATE_EXPRESSIONS
    }
    for name, source in sources.items():
        if restore_variant_to_control(source, name) != baseline_source:
            raise RuntimeError(f"Structural comparison failed for {name}")
    interpreters = {
        name: DSLXInterpreter.from_program(source) for name, source in sources.items()
    }
    output.mkdir(parents=True, exist_ok=False)
    variants_dir = output / "variants"
    variants_dir.mkdir()
    variant_hashes: dict[str, str] = {}
    for name, source in sources.items():
        encoded = source.encode("utf-8")
        variant_hashes[name] = _sha256_bytes(encoded)
        (variants_dir / f"{name}.dslx").write_bytes(encoded)

    independent_parts: dict[str, list[pd.DataFrame]] = {name: [] for name in sources}
    traversal_parts: dict[str, list[pd.DataFrame]] = {name: [] for name in sources}
    counters = {name: _empty_counters() for name in sources}
    data_starts: dict[str, str] = {}
    data_cutoffs: dict[str, str] = {}
    db = get_db()
    try:
        tickers = _resolve_shortlist_universe(db=db, scan_scope=SCOPE, ticker_list=None)
        for offset in range(0, len(tickers), 50):
            batch = tickers[offset : offset + 50]
            frames = db.get_ohlcv_frames(batch)
            for ticker in batch:
                prepared = prepare_research_frame(frames.get(ticker, pd.DataFrame()))
                if not prepared.empty:
                    data_starts[ticker] = str(
                        pd.Timestamp(prepared["date"].iloc[0]).date()
                    )
                    data_cutoffs[ticker] = str(
                        pd.Timestamp(prepared["date"].iloc[-1]).date()
                    )
                for name, interpreter in interpreters.items():
                    independent = build_independent_match_dataset(
                        ticker,
                        prepared,
                        entry_interpreter=interpreter,
                        target_return_pct=TARGET_RETURN_PCT,
                        horizon_sessions=HORIZON_SESSIONS,
                        history_years=HISTORY_YEARS,
                        frame_is_prepared=True,
                    )
                    if not independent.empty:
                        independent_parts[name].append(independent)
                    traversal, stats = analyze_ticker_windows(
                        ticker,
                        prepared,
                        target_return_pct=TARGET_RETURN_PCT,
                        max_window_days=HORIZON_SESSIONS,
                        history_years=HISTORY_YEARS,
                        frame_is_prepared=True,
                        entry_interpreter=interpreter,
                        entry_strategy=name,
                    )
                    if not traversal.empty:
                        traversal_parts[name].append(traversal)
                    counters[name]["tickers_scanned"] += 1
                    if not prepared.empty:
                        counters[name]["tickers_with_data"] += 1
                    for key, value in stats.items():
                        counters[name][key] += int(value)
            print(
                f"Processed {min(offset + len(batch), len(tickers))}/{len(tickers)}",
                flush=True,
            )
    finally:
        db.close()

    independent = {name: _concat(parts) for name, parts in independent_parts.items()}
    traversal = {name: _concat(parts) for name, parts in traversal_parts.items()}
    results: dict[str, Any] = {}
    for name in sources:
        independent[name].to_csv(output / f"{name}_independent.csv", index=False)
        traversal[name].to_csv(output / f"{name}_traversal.csv", index=False)
        results[name] = {
            "expression": COMPRESSION_STATE_EXPRESSIONS[name],
            "variant_sha256": variant_hashes[name],
            "independent": _outcome_summary(independent[name]),
            "normal_traversal": _traversal_summary(traversal[name], counters[name]),
        }

    overlap = _overlap(independent)
    pd.DataFrame(overlap).to_csv(output / "overlap.csv", index=False)
    control = results["body_within_control"]
    eligible = [
        (name, result)
        for name, result in results.items()
        if name != "body_within_control"
        and result["independent"]["resolved_outcomes"]
        >= MIN_RESOLVED_FOR_RECOMMENDATION
        and result["independent"]["matching_tickers"] >= MIN_TICKERS_FOR_RECOMMENDATION
        and result["independent"]["hit_rate_pct"]
        > control["independent"]["hit_rate_pct"]
        and result["normal_traversal"]["hit_rate_pct"]
        > control["normal_traversal"]["hit_rate_pct"]
    ]
    supported = max(
        eligible,
        key=lambda item: (
            item[1]["independent"]["wilson_95_pct"][0],
            item[1]["independent"]["resolved_outcomes"],
        ),
        default=None,
    )
    if supported is None:
        recommendation = {
            "decision": "no_change_supported",
            "state": None,
            "reason": (
                "No non-control state met the minimum sample requirements and "
                "exceeded the control hit rate in both independent and normal-"
                "traversal views."
            ),
        }
    else:
        name, result = supported
        recommendation = {
            "decision": "candidate_for_further_sign_off",
            "state": name,
            "expression": COMPRESSION_STATE_EXPRESSIONS[name],
            "reason": (
                f"{name} met the declared sample minimums and exceeded the "
                "control point estimate in both evaluation views. This remains "
                "exploratory and requires explicit sign-off before editing DSLX."
            ),
            "result": result,
        }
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
        "experiment": "Issue-021 single-candle EMA-20 compression states",
        "run_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "scope": SCOPE,
        "target_return_pct": TARGET_RETURN_PCT,
        "horizon_sessions": HORIZON_SESSIONS,
        "history_years_ceiling": HISTORY_YEARS,
        "baseline_path": str(BASELINE_PATH),
        "baseline_sha256": baseline_hash,
        "variant_hashes": variant_hashes,
        "universe": universe,
        "results": results,
        "overlap": overlap,
        "recommendation_thresholds": {
            "minimum_resolved_outcomes": MIN_RESOLVED_FOR_RECOMMENDATION,
            "minimum_matching_tickers": MIN_TICKERS_FOR_RECOMMENDATION,
            "must_exceed_control_in_independent_and_normal_traversal": True,
        },
        "recommendation": recommendation,
        "limitations": [
            "The local Swedish cache is materially shorter than five years.",
            "The current universe has survivorship and selection bias.",
            "Independent matches may overlap.",
            "Target-hit rates omit costs, slippage, sizing, and capital constraints.",
        ],
    }
    safe = cast(dict[str, Any], _json_safe(summary))
    (output / "summary.json").write_text(json.dumps(safe, indent=2), encoding="utf-8")
    _write_report(output, safe)
    print(
        json.dumps(
            {
                "results": results,
                "recommendation": recommendation,
                "output": str(output),
            },
            indent=2,
        )
    )
    return safe


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or Path("data/research") / (
        "issue021_compression_states_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    )
    run(output)


if __name__ == "__main__":
    main()
