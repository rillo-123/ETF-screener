"""Compare frozen compression breakout with its resistance-headroom filter."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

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

SCOPE = "nasdaq"
TARGET_RETURN_PCT = 13.0
HORIZON_SESSIONS = 30
HISTORY_YEARS = 3
BASE_PATH = Path("strategies/dslx/ha_compression_breakout.dslx")
HEADROOM_PATH = Path("strategies/dslx/ha_compression_breakout_headroom.dslx")
FROZEN_HASHES = {
    "baseline": "f94c36bdefa22fb6900ec7e020fc3dce8f264eda27534c27bd30ba6b2c006745",
    "headroom": "a98ce15b4a0512c6de72597cf748b84526cd40f57f38e1ee159e234682c172ed",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_frozen() -> tuple[DSLXInterpreter, DSLXInterpreter, DSLXInterpreter]:
    for name, path in (("baseline", BASE_PATH), ("headroom", HEADROOM_PATH)):
        actual = _sha256(path)
        if actual != FROZEN_HASHES[name]:
            raise RuntimeError(
                f"Frozen {name} strategy changed: expected "
                f"{FROZEN_HASHES[name]}, got {actual}"
            )
    baseline_source = BASE_PATH.read_text(encoding="utf-8")
    headroom_source = HEADROOM_PATH.read_text(encoding="utf-8")
    filter_line = "      && overhead_resistance.clear_to(close * 1.13, atr(14) * 0.5)\n"
    if headroom_source.count(filter_line) != 1:
        raise RuntimeError("The frozen headroom predicate was not found exactly once")
    observed_source = headroom_source.replace(filter_line, "", 1).replace(
        "ha_compression_breakout_headroom", "ha_compression_breakout_observed"
    )
    return (
        DSLXInterpreter.from_program(baseline_source),
        DSLXInterpreter.from_program(observed_source),
        DSLXInterpreter.from_program(headroom_source),
    )


def wilson_interval(successes: int, resolved: int) -> tuple[float, float] | None:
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
    return round(100.0 * (center - spread), 2), round(100.0 * (center + spread), 2)


def independent_summary(frame: pd.DataFrame) -> dict[str, Any]:
    summary: dict[str, Any] = dict(summarize_outcomes(frame))
    successes = int(summary["successful_outcomes"])
    failures = int(summary["failed_outcomes"])
    resolved = int(summary["resolved_outcomes"])
    hit_days = pd.to_numeric(
        frame.loc[frame["outcome"] == "success", "days_to_target"],
        errors="coerce",
    ).dropna()
    summary.update(
        {
            "success_failure_quotient_pct": (
                round(100.0 * successes / failures, 2) if failures else None
            ),
            "wilson_95_pct": wilson_interval(successes, resolved),
            "median_days_to_target": (
                round(float(hit_days.median()), 2) if not hit_days.empty else None
            ),
            "matching_tickers": (
                int(frame["ticker"].nunique()) if not frame.empty else 0
            ),
        }
    )
    return summary


def classify_headroom(frame: pd.DataFrame) -> pd.DataFrame:
    """Attach the predeclared resistance class to observation-only matches."""
    result = frame.copy()
    if result.empty:
        result["resistance_class"] = pd.Series(dtype="object")
        return result
    prefix = "entry_breakout_"

    def true_value(value: object) -> bool:
        return bool(value) if pd.notna(value) else False

    def classify(row: pd.Series) -> str:
        if not true_value(row.get(prefix + "resistance_history_complete")):
            return "insufficient_history"
        if not true_value(row.get(prefix + "resistance_exists")):
            return "no_resistance"
        if true_value(row.get(prefix + "target_blocked")):
            return "blocked"
        if not true_value(row.get(prefix + "target_clear_with_buffer")):
            return "target_collision"
        return "clear"

    result["resistance_class"] = result.apply(classify, axis=1)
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


def _add_counters(target: dict[str, int], source: dict[str, int]) -> None:
    for key, value in source.items():
        target[key] = target.get(key, 0) + int(value)


def traversal_summary(frame: pd.DataFrame, counters: dict[str, int]) -> dict[str, Any]:
    successes = int(counters["successful_windows"])
    failures = int(counters["failed_windows"])
    resolved = successes + failures
    hit_days = pd.to_numeric(
        frame.loc[frame["target_hit"] == 1, "days_to_target"], errors="coerce"
    ).dropna()
    return {
        **counters,
        **calculate_research_rates(successes, failures),
        "resolved_windows": resolved,
        "wilson_95_pct": wilson_interval(successes, resolved),
        "median_days_to_target": (
            round(float(hit_days.median()), 2) if not hit_days.empty else None
        ),
        "matching_tickers": (int(frame["ticker"].nunique()) if not frame.empty else 0),
    }


def _concat_frames(parts: list[pd.DataFrame]) -> pd.DataFrame:
    if not parts:
        return pd.DataFrame()
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message="The behavior of DataFrame concatenation with empty or all-NA",
            category=FutureWarning,
        )
        return pd.concat(parts, ignore_index=True)


def run(output: Path) -> dict[str, Any]:
    baseline, observed, headroom = _load_frozen()
    output.mkdir(parents=True, exist_ok=False)
    independent_parts: dict[str, list[pd.DataFrame]] = {
        "observed": [],
        "headroom": [],
    }
    traversal_parts: dict[str, list[pd.DataFrame]] = {
        "baseline": [],
        "headroom": [],
    }
    counters = {name: _empty_counters() for name in traversal_parts}
    db = get_db()
    try:
        tickers = _resolve_shortlist_universe(db=db, scan_scope=SCOPE, ticker_list=None)
        for offset in range(0, len(tickers), 50):
            batch = tickers[offset : offset + 50]
            frames = db.get_ohlcv_frames(batch)
            for ticker in batch:
                prepared = prepare_research_frame(frames.get(ticker, pd.DataFrame()))
                for name, interpreter in (
                    ("observed", observed),
                    ("headroom", headroom),
                ):
                    part = build_independent_match_dataset(
                        ticker,
                        prepared,
                        entry_interpreter=interpreter,
                        target_return_pct=TARGET_RETURN_PCT,
                        horizon_sessions=HORIZON_SESSIONS,
                        history_years=HISTORY_YEARS,
                        frame_is_prepared=True,
                    )
                    if not part.empty:
                        independent_parts[name].append(part)
                for name, interpreter in (
                    ("baseline", baseline),
                    ("headroom", headroom),
                ):
                    rows, stats = analyze_ticker_windows(
                        ticker,
                        prepared,
                        target_return_pct=TARGET_RETURN_PCT,
                        max_window_days=HORIZON_SESSIONS,
                        history_years=HISTORY_YEARS,
                        frame_is_prepared=True,
                        entry_interpreter=interpreter,
                        entry_strategy=name,
                    )
                    if not rows.empty:
                        traversal_parts[name].append(rows)
                    counters[name]["tickers_scanned"] += 1
                    if not prepared.empty:
                        counters[name]["tickers_with_data"] += 1
                    _add_counters(counters[name], stats)
            print(
                f"Processed {min(offset + len(batch), len(tickers))}/{len(tickers)}",
                flush=True,
            )
    finally:
        db.close()

    independent = {
        name: _concat_frames(parts) for name, parts in independent_parts.items()
    }
    independent["observed"] = classify_headroom(independent["observed"])
    traversal = {name: _concat_frames(parts) for name, parts in traversal_parts.items()}
    independent["observed"].to_csv(
        output / "baseline_independent_with_resistance.csv", index=False
    )
    independent["headroom"].to_csv(output / "headroom_independent.csv", index=False)
    for name, frame in traversal.items():
        frame.to_csv(output / f"{name}_traversal.csv", index=False)

    classifications = {
        name: independent_summary(group.reset_index(drop=True))
        for name, group in independent["observed"].groupby(
            "resistance_class", dropna=False
        )
    }
    summary = {
        "experiment": "Issue-019 frozen compression resistance comparison",
        "run_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "scope": SCOPE,
        "target_return_pct": TARGET_RETURN_PCT,
        "horizon_sessions": HORIZON_SESSIONS,
        "history_years": HISTORY_YEARS,
        "configured_tickers": len(tickers),
        "frozen_hashes": FROZEN_HASHES,
        "independent_baseline": independent_summary(independent["observed"]),
        "independent_headroom": independent_summary(independent["headroom"]),
        "resistance_classes": classifications,
        "normal_traversal_baseline": traversal_summary(
            traversal["baseline"], counters["baseline"]
        ),
        "normal_traversal_headroom": traversal_summary(
            traversal["headroom"], counters["headroom"]
        ),
        "limitations": [
            "The resistance parameters are an unvalidated hypothesis.",
            "Nasdaq was already observed during compression-rule development and is not an untouched holdout.",
            "Independent matches can overlap and traversal omits portfolio capital constraints and trading costs.",
        ],
    }
    (output / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))
    print(f"Results: {output}")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or Path("data/research") / (
        "issue019_headroom_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    )
    run(output)


if __name__ == "__main__":
    main()
