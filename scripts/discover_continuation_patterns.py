"""Build an independent fixed-target dataset for continuation-pattern research."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from ETF_screener.dashboard.app_fast import get_db, _resolve_shortlist_universe
from ETF_screener.dslx import DSLXInterpreter
from ETF_screener.pattern_discovery import (
    CAUSAL_FEATURE_COLUMNS,
    build_independent_match_dataset,
    compare_features,
    purged_chronological_split,
    summarize_outcomes,
)


def _json_safe(value):
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if not np.isfinite(value) else float(value)
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return value


def _period_summary(frame: pd.DataFrame) -> dict[str, object]:
    summary: dict[str, object] = {}
    summary.update(summarize_outcomes(frame))
    successes = frame.loc[frame["outcome"] == "success", "days_to_target"]
    summary.update(
        {
            "tickers": int(frame["ticker"].nunique()) if not frame.empty else 0,
            "median_days_to_target": (
                float(pd.to_numeric(successes).median())
                if not successes.empty
                else None
            ),
        }
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--strategy",
        type=Path,
        default=Path("strategies/dslx/ha_trend_continuation2.dslx"),
    )
    parser.add_argument("--scope", default="sweden")
    parser.add_argument("--target", type=float, default=15.0)
    parser.add_argument("--horizon", type=int, default=30)
    parser.add_argument("--history-years", type=int, default=5)
    parser.add_argument("--validation-start", default="2026-01-01")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.target <= 0 or args.horizon < 1 or args.history_years < 1:
        parser.error("target, horizon and history-years must be positive")

    output = args.output or (
        Path("data/research") / f"continuation_{int(args.target)}_{args.horizon}_"
        f"{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    )
    output.mkdir(parents=True, exist_ok=False)
    source = args.strategy.read_text(encoding="utf-8")
    interpreter = DSLXInterpreter.from_program(source)
    parts = []
    db = get_db()
    try:
        tickers = _resolve_shortlist_universe(
            db=db, scan_scope=args.scope, ticker_list=None
        )
        for offset in range(0, len(tickers), 50):
            batch = tickers[offset : offset + 50]
            frames = db.get_ohlcv_frames(batch)
            for ticker in batch:
                part = build_independent_match_dataset(
                    ticker,
                    frames.get(ticker, pd.DataFrame()),
                    entry_interpreter=interpreter,
                    target_return_pct=args.target,
                    horizon_sessions=args.horizon,
                    history_years=args.history_years,
                )
                if not part.empty:
                    parts.append(part)
            print(
                f"Processed {min(offset + len(batch), len(tickers))}/{len(tickers)}",
                flush=True,
            )
    finally:
        db.close()

    dataset = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    dataset.to_csv(output / "independent_matches.csv", index=False)
    split = purged_chronological_split(dataset, validation_start=args.validation_start)
    comparison = compare_features(split.discovery)
    comparison["absolute_standardized_difference"] = comparison[
        "standardized_mean_difference"
    ].abs()
    comparison = comparison.sort_values(
        "absolute_standardized_difference", ascending=False, na_position="last"
    )
    comparison.to_csv(output / "discovery_feature_comparison.csv", index=False)
    missingness = (
        dataset.loc[:, list(CAUSAL_FEATURE_COLUMNS)]
        .isna()
        .sum()
        .rename("missing_count")
        .to_frame()
    )
    missingness["available_count"] = len(dataset) - missingness["missing_count"]
    missingness.to_csv(output / "feature_missingness.csv")
    summary = {
        "strategy_file": str(args.strategy),
        "scope": args.scope,
        "configured_tickers": len(tickers),
        "target_return_pct": args.target,
        "horizon_sessions": args.horizon,
        "history_years": args.history_years,
        "validation_start": args.validation_start,
        "all_matches": _period_summary(dataset),
        "discovery": _period_summary(split.discovery),
        "validation": _period_summary(split.validation),
        "purged_boundary_rows": len(split.purged),
        "first_entry_date": (
            str(pd.to_datetime(dataset["entry_date"]).min().date())
            if not dataset.empty
            else None
        ),
        "last_entry_date": (
            str(pd.to_datetime(dataset["entry_date"]).max().date())
            if not dataset.empty
            else None
        ),
    }
    (output / "summary.json").write_text(
        json.dumps(_json_safe(summary), indent=2), encoding="utf-8"
    )
    (output / "strategy.dslx").write_text(source, encoding="utf-8")
    print(json.dumps(_json_safe(summary), indent=2))
    print(f"Results: {output}")


if __name__ == "__main__":
    main()
