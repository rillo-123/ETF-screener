"""Externally validate the frozen Sweden 15/30 continuation rules on Nasdaq."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypedDict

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
TARGET_RETURN_PCT = 15.0
HORIZON_SESSIONS = 30
HISTORY_YEARS = 5
FOCUS_FILE = Path("config/nasdaq_focus.json")
METADATA_FILE = Path("config/nasdaq.json")


class FrozenStrategySpec(TypedDict):
    path: Path
    sha256: str


FROZEN_STRATEGIES: dict[str, FrozenStrategySpec] = {
    "permissive": {
        "path": Path("strategies/dslx/ha_trend_continuation2.dslx"),
        "sha256": "ffd5e30ca234110a4d9356a0a864bbcc56c99f8411e4ecb6bf415bc8fd054644",
    },
    "selected": {
        "path": Path("strategies/dslx/ha_continuation_15_in_30.dslx"),
        "sha256": "8ca01964b919b1c3b583c110c48c49d9745e24d42d8417481e6c35c2d79c564c",
    },
}
SWEDEN_REFERENCE = {
    "permissive": {
        "raw_matches": 295,
        "resolved_outcomes": 277,
        "successful_outcomes": 71,
        "failed_outcomes": 206,
        "unresolved_outcomes": 18,
        "hit_rate_pct": 25.63,
    },
    "selected": {
        "raw_matches": 120,
        "resolved_outcomes": 116,
        "successful_outcomes": 51,
        "failed_outcomes": 65,
        "unresolved_outcomes": 4,
        "hit_rate_pct": 43.97,
    },
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_frozen_strategies() -> dict[str, tuple[Path, str, DSLXInterpreter]]:
    """Load only the signed-off files and reject any post-sign-off edit."""
    loaded = {}
    for name, specification in FROZEN_STRATEGIES.items():
        path = specification["path"]
        expected = specification["sha256"]
        actual = _sha256(path)
        if actual != expected:
            raise RuntimeError(
                f"Frozen {name} strategy changed: expected {expected}, got {actual}"
            )
        source = path.read_text(encoding="utf-8")
        loaded[name] = (path, actual, DSLXInterpreter.from_program(source))
    return loaded


def wilson_interval(successes: int, resolved: int) -> tuple[float, float] | None:
    """Return a two-sided 95% Wilson interval as percentages."""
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


def ticker_concentration(frame: pd.DataFrame) -> pd.DataFrame:
    columns = [
        "ticker",
        "raw_matches",
        "resolved_outcomes",
        "successful_outcomes",
        "failed_outcomes",
        "unresolved_outcomes",
        "hit_rate_pct",
        "match_share_pct",
        "success_share_pct",
    ]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    rows = []
    total_matches = len(frame)
    total_successes = int((frame["outcome"] == "success").sum())
    for ticker, group in frame.groupby("ticker", sort=True):
        summary = summarize_outcomes(group)
        successes = int(summary["successful_outcomes"])
        rows.append(
            {
                "ticker": ticker,
                **summary,
                "match_share_pct": round(100.0 * len(group) / total_matches, 2),
                "success_share_pct": (
                    round(100.0 * successes / total_successes, 2)
                    if total_successes
                    else 0.0
                ),
            }
        )
    return pd.DataFrame(rows, columns=columns).sort_values(
        ["raw_matches", "successful_outcomes", "ticker"],
        ascending=[False, False, True],
    )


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


def _sector_availability() -> dict[str, Any]:
    metadata = json.loads(METADATA_FILE.read_text(encoding="utf-8"))
    usable = sum(
        bool(item.get("sector") or item.get("industry")) for item in metadata.values()
    )
    return {
        "available": bool(usable),
        "tickers_with_sector_or_industry": usable,
        "note": (
            "config/nasdaq.json contains no sector or industry fields"
            if not usable
            else None
        ),
    }


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    return value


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


def transport_conclusion(results: dict[str, Any]) -> dict[str, Any]:
    baseline = results["permissive"]
    selected = results["selected"]
    independent_gain = round(
        selected["independent"]["hit_rate_pct"]
        - baseline["independent"]["hit_rate_pct"],
        2,
    )
    traversal_gain = round(
        selected["normal_traversal"]["hit_rate_pct"]
        - baseline["normal_traversal"]["hit_rate_pct"],
        2,
    )
    supportive = (
        independent_gain > 0
        and traversal_gain > 0
        and selected["independent"]["resolved_outcomes"] >= 100
        and selected["independent"]["matching_tickers"] >= 20
    )
    return {
        "assessment": "supportive" if supportive else "not supportive",
        "independent_hit_rate_gain_percentage_points": independent_gain,
        "normal_traversal_hit_rate_gain_percentage_points": traversal_gain,
        "interpretation": (
            "The frozen selected rule improved on the permissive baseline in both "
            "views while retaining a broad multi-ticker sample. This supports "
            "cross-market transport, but does not establish profitability."
            if supportive
            else "The frozen rule did not satisfy the predeclared transport criteria."
        ),
    }


def run(output: Path) -> dict[str, Any]:
    frozen = load_frozen_strategies()
    focus = json.loads(FOCUS_FILE.read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=False)
    independent_parts: dict[str, list[pd.DataFrame]] = {name: [] for name in frozen}
    traversal_parts: dict[str, list[pd.DataFrame]] = {name: [] for name in frozen}
    traversal_counters = {name: _empty_counters() for name in frozen}
    data_cutoffs: dict[str, str] = {}

    db = get_db()
    try:
        tickers = _resolve_shortlist_universe(db=db, scan_scope=SCOPE, ticker_list=None)
        if not tickers:
            raise RuntimeError("The focused Nasdaq scope contains no eligible tickers")
        for offset in range(0, len(tickers), 50):
            batch = tickers[offset : offset + 50]
            frames = db.get_ohlcv_frames(batch)
            for ticker in batch:
                prepared = prepare_research_frame(frames.get(ticker, pd.DataFrame()))
                if not prepared.empty:
                    data_cutoffs[ticker] = str(
                        pd.Timestamp(prepared["date"].iloc[-1]).date()
                    )
                for name, (_path, _digest, interpreter) in frozen.items():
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
                    traversal, counters = analyze_ticker_windows(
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
                    traversal_counters[name]["tickers_scanned"] += 1
                    if not prepared.empty:
                        traversal_counters[name]["tickers_with_data"] += 1
                    _add_counters(traversal_counters[name], counters)
            print(
                f"Processed {min(offset + len(batch), len(tickers))}/{len(tickers)}",
                flush=True,
            )
    finally:
        db.close()

    exact_universe = {
        "scope": SCOPE,
        "focus_name": focus.get("name"),
        "focus_as_of": focus.get("as_of"),
        "focus_selection": focus.get("selection"),
        "configured_focus_tickers": len(focus.get("tickers", [])),
        "resolved_tickers": tickers,
        "resolved_ticker_count": len(tickers),
        "per_ticker_data_cutoff": data_cutoffs,
        "earliest_data_cutoff": min(data_cutoffs.values()) if data_cutoffs else None,
        "latest_data_cutoff": max(data_cutoffs.values()) if data_cutoffs else None,
    }
    (output / "universe.json").write_text(
        json.dumps(exact_universe, indent=2), encoding="utf-8"
    )

    results: dict[str, Any] = {}
    for name in frozen:
        independent = _concat_frames(independent_parts[name])
        traversal = _concat_frames(traversal_parts[name])
        independent.to_csv(output / f"{name}_independent_matches.csv", index=False)
        traversal.to_csv(output / f"{name}_traversal.csv", index=False)
        concentration = ticker_concentration(independent)
        concentration.to_csv(output / f"{name}_ticker_concentration.csv", index=False)
        results[name] = {
            "independent": independent_summary(independent),
            "normal_traversal": traversal_summary(traversal, traversal_counters[name]),
            "concentration": {
                "largest_ticker_match_share_pct": (
                    float(concentration["match_share_pct"].max())
                    if not concentration.empty
                    else 0.0
                ),
                "largest_ticker_success_share_pct": (
                    float(concentration["success_share_pct"].max())
                    if not concentration.empty
                    else 0.0
                ),
            },
        }

    summary = {
        "experiment": "Issue-017 frozen Nasdaq cross-market validation",
        "run_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "scope": SCOPE,
        "target_return_pct": TARGET_RETURN_PCT,
        "horizon_sessions": HORIZON_SESSIONS,
        "history_years": HISTORY_YEARS,
        "frozen_strategies": {
            name: {"path": str(path), "sha256": digest}
            for name, (path, digest, _interpreter) in frozen.items()
        },
        "universe": exact_universe,
        "sector_concentration": _sector_availability(),
        "nasdaq_results": results,
        "transport_conclusion": transport_conclusion(results),
        "sweden_reference": SWEDEN_REFERENCE,
        "limitations": [
            "The current liquid Nasdaq 400 is selected using recent information; "
            "historical results therefore have survivorship and selection bias.",
            "Independent matches can overlap and are not independent portfolio trades.",
            "Target-hit rates omit transaction costs, slippage, sizing, and portfolio "
            "capital constraints.",
        ],
    }
    (output / "summary.json").write_text(
        json.dumps(_json_safe(summary), indent=2), encoding="utf-8"
    )
    print(json.dumps(_json_safe(summary), indent=2))
    print(f"Results: {output}")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or Path("data/research") / (
        "issue017_nasdaq_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    )
    run(output)


if __name__ == "__main__":
    main()
