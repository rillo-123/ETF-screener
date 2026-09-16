"""Close-based sliding-window research for parameter discovery."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from bisect import bisect_left
import hashlib
from threading import Lock
from typing import Any

import numpy as np
import pandas as pd

from ETF_screener.dslx import DSLXInterpreter
from ETF_screener.slope import log_regression_trend

LEGACY_FEATURE_COLUMNS = [
    "rsi_21_slope_legacy_1d",
    "ema_20_slope_legacy_1d",
    "ema_50_slope_legacy_1d",
    "ema_200_slope_legacy_1d",
]
NORMALIZED_FEATURE_COLUMNS = [
    "ema_20_slope_pct_5",
    "ema_20_slope_pct_10",
    "ema_20_slope_pct_20",
    "ema_50_slope_pct_10",
    "ema_50_slope_pct_20",
    "ema_200_slope_pct_20",
    "ema_200_slope_pct_50",
    "rsi_21_point_slope_5",
    "rsi_21_point_slope_10",
    "rsi_21_point_slope_20",
    "ema_20_slope_acceleration_5_20",
    "ema_50_slope_acceleration_10_20",
    "rsi_21_slope_acceleration_5_20",
]
REGRESSION_FEATURE_COLUMNS = [
    "ema_20_reg_slope_pct_10",
    "ema_20_reg_r_squared_10",
    "ema_20_reg_slope_pct_20",
    "ema_20_reg_r_squared_20",
    "ema_50_reg_slope_pct_20",
    "ema_50_reg_r_squared_20",
    "ema_200_reg_slope_pct_20",
    "ema_200_reg_r_squared_20",
    "ema_200_reg_slope_pct_50",
    "ema_200_reg_r_squared_50",
]
RESEARCH_FEATURE_COLUMNS = [
    *LEGACY_FEATURE_COLUMNS,
    *NORMALIZED_FEATURE_COLUMNS,
    *REGRESSION_FEATURE_COLUMNS,
]
RESEARCH_FEATURE_LABELS = {
    "rsi_21_slope_legacy_1d": "RSI 21 slope · 1d (legacy)",
    "ema_20_slope_legacy_1d": "EMA 20 slope · 1d (legacy)",
    "ema_50_slope_legacy_1d": "EMA 50 slope · 1d (legacy)",
    "ema_200_slope_legacy_1d": "EMA 200 slope · 1d (legacy)",
    "ema_20_slope_pct_5": "EMA 20 normalized slope · 5d",
    "ema_20_slope_pct_10": "EMA 20 normalized slope · 10d",
    "ema_20_slope_pct_20": "EMA 20 normalized slope · 20d",
    "ema_50_slope_pct_10": "EMA 50 normalized slope · 10d",
    "ema_50_slope_pct_20": "EMA 50 normalized slope · 20d",
    "ema_200_slope_pct_20": "EMA 200 normalized slope · 20d",
    "ema_200_slope_pct_50": "EMA 200 normalized slope · 50d",
    "rsi_21_point_slope_5": "RSI 21 point slope · 5d",
    "rsi_21_point_slope_10": "RSI 21 point slope · 10d",
    "rsi_21_point_slope_20": "RSI 21 point slope · 20d",
    "ema_20_slope_acceleration_5_20": "EMA 20 acceleration · 5d−20d",
    "ema_50_slope_acceleration_10_20": "EMA 50 acceleration · 10d−20d",
    "rsi_21_slope_acceleration_5_20": "RSI 21 acceleration · 5d−20d",
    "ema_20_reg_slope_pct_10": "EMA 20 fitted slope · 10d",
    "ema_20_reg_r_squared_10": "EMA 20 fit R² · 10d",
    "ema_20_reg_slope_pct_20": "EMA 20 fitted slope · 20d",
    "ema_20_reg_r_squared_20": "EMA 20 fit R² · 20d",
    "ema_50_reg_slope_pct_20": "EMA 50 fitted slope · 20d",
    "ema_50_reg_r_squared_20": "EMA 50 fit R² · 20d",
    "ema_200_reg_slope_pct_20": "EMA 200 fitted slope · 20d",
    "ema_200_reg_r_squared_20": "EMA 200 fit R² · 20d",
    "ema_200_reg_slope_pct_50": "EMA 200 fitted slope · 50d",
    "ema_200_reg_r_squared_50": "EMA 200 fit R² · 50d",
}
RESEARCH_COLUMNS = [
    "window_name",
    "ticker",
    "entry_strategy",
    "outcome",
    "target_hit",
    "start_date",
    "window_end_date",
    "target_date",
    "start_close",
    "end_close",
    "target_close",
    "profit_pct",
    "maximum_profit_pct",
    "maximum_drawdown_pct",
    "days_to_target",
    *RESEARCH_FEATURE_COLUMNS,
]


class PreparedFrameCache:
    """Thread-safe bounded LRU cache for parameter-independent ticker features."""

    def __init__(self, max_entries: int = 1024) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self.max_entries = int(max_entries)
        self._entries: OrderedDict[tuple[str, str], pd.DataFrame] = OrderedDict()
        self._lock = Lock()

    def get(self, ticker: str, revision: str) -> pd.DataFrame | None:
        key = (str(ticker).upper(), str(revision))
        with self._lock:
            frame = self._entries.get(key)
            if frame is None:
                return None
            self._entries.move_to_end(key)
            return frame.copy(deep=True)

    def put(self, ticker: str, revision: str, frame: pd.DataFrame) -> None:
        normalized_ticker = str(ticker).upper()
        key = (normalized_ticker, str(revision))
        with self._lock:
            stale_keys = [
                item for item in self._entries if item[0] == normalized_ticker
            ]
            for stale_key in stale_keys:
                self._entries.pop(stale_key, None)
            self._entries[key] = frame.copy(deep=True)
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


PREPARED_FRAME_CACHE = PreparedFrameCache()


class EntryMatchCache:
    """Bounded index of complete DSLX entry matches on unchanged candle data."""

    def __init__(self, max_entries: int = 1024) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self.max_entries = int(max_entries)
        self._entries: OrderedDict[
            tuple[str, str, str, int],
            tuple[tuple[int, ...], dict[int, dict[str, object]]],
        ] = OrderedDict()
        self._lock = Lock()

    @staticmethod
    def key(
        ticker: str,
        frame: pd.DataFrame,
        interpreter: DSLXInterpreter,
        start_endpoint: int,
    ) -> tuple[str, str, str, int]:
        strategy = hashlib.sha256(
            repr((interpreter.strategy, interpreter.universes)).encode("utf-8")
        ).hexdigest()
        # Hash the actual candles, so a same-date correction also invalidates
        # matches. Indicator/research columns cannot alter DSLX entry semantics.
        candles = frame[["date", "open", "high", "low", "close", "volume"]]
        candle_hashes = pd.util.hash_pandas_object(candles, index=False)
        revision = hashlib.sha256(candle_hashes.to_numpy().tobytes()).hexdigest()
        return str(ticker).upper(), strategy, revision, int(start_endpoint)

    def get(
        self, key: tuple[str, str, str, int]
    ) -> tuple[list[int], dict[int, dict[str, object]]] | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            endpoints, observations = entry
            return list(endpoints), {
                index: dict(row) for index, row in observations.items()
            }

    def put(
        self,
        key: tuple[str, str, str, int],
        endpoints: list[int],
        observations: dict[int, dict[str, object]],
    ) -> None:
        with self._lock:
            # Keep only the newest candle revision for this ticker and strategy.
            for stale in list(self._entries):
                if stale[:2] == key[:2] and stale[2] != key[2]:
                    self._entries.pop(stale, None)
            self._entries[key] = (
                tuple(endpoints),
                {index: dict(row) for index, row in observations.items()},
            )
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


ENTRY_MATCH_CACHE = EntryMatchCache()


def calculate_research_rates(
    successful_windows: int, failed_windows: int
) -> dict[str, int | float | str | None]:
    """Return conventional hit rate and the distinct success/failure quotient."""
    successes = max(0, int(successful_windows))
    failures = max(0, int(failed_windows))
    completed = successes + failures
    hit_rate = round(successes * 100.0 / completed, 2) if completed else None
    if failures:
        quotient = round(successes * 100.0 / failures, 2)
        quotient_state = "finite"
    elif successes:
        quotient = None
        quotient_state = "no_failures"
    else:
        quotient = None
        quotient_state = "no_resolved_windows"
    return {
        "windows_completed": completed,
        "hit_rate_pct": hit_rate,
        "success_failure_quotient_pct": quotient,
        "success_failure_quotient_state": quotient_state,
    }


def _finite_feature_rows(frame: pd.DataFrame, features: list[str]) -> pd.DataFrame:
    selected = pd.DataFrame(index=frame.index)
    selected["target_hit"] = pd.to_numeric(frame["target_hit"], errors="coerce")
    for feature in features:
        selected[feature] = pd.to_numeric(frame[feature], errors="coerce")
    finite = np.isfinite(selected[features].to_numpy(dtype=float)).all(axis=1)
    valid_outcome = selected["target_hit"].isin([0, 1]).to_numpy()
    return selected.loc[finite & valid_outcome].copy()


def _quantile_codes(
    values: pd.Series, bins: int
) -> tuple[pd.Series, list[dict[str, float | int | str]]]:
    numeric = pd.to_numeric(values, errors="coerce").astype(float)
    if numeric.nunique() <= 1:
        value = float(numeric.iloc[0])
        return pd.Series(0, index=numeric.index, dtype=int), [
            {"index": 0, "minimum": value, "maximum": value, "label": f"{value:.3f}"}
        ]

    codes = pd.qcut(
        numeric,
        q=min(int(bins), int(numeric.nunique())),
        labels=False,
        duplicates="drop",
    ).astype(int)
    ranges: list[dict[str, float | int | str]] = []
    for code in sorted(codes.unique()):
        members = numeric.loc[codes == code]
        minimum = float(members.min())
        maximum = float(members.max())
        ranges.append(
            {
                "index": int(code),
                "minimum": minimum,
                "maximum": maximum,
                "label": f"{minimum:.3f} to {maximum:.3f}",
            }
        )
    return codes, ranges


def build_research_pattern_analysis(
    frame: pd.DataFrame,
    *,
    feature: str,
    x_feature: str,
    y_feature: str,
    bins: int = 10,
    minimum_cell_count: int = 20,
) -> dict[str, object]:
    """Aggregate a full labeled research result for compact visual exploration."""
    if not 4 <= int(bins) <= 20:
        raise ValueError("Quantile bins must be between 4 and 20")
    if int(minimum_cell_count) < 1:
        raise ValueError("Minimum cell count must be positive")
    requested = [feature, x_feature, y_feature]
    unknown = [name for name in requested if name not in RESEARCH_FEATURE_COLUMNS]
    if unknown:
        raise ValueError(f"Unknown research feature: {unknown[0]}")
    missing = [name for name in requested if name not in frame.columns]
    if missing:
        raise ValueError(f"Feature is unavailable in this export: {missing[0]}")
    if "target_hit" not in frame.columns:
        raise ValueError("Research export has no target labels")

    outcomes = pd.to_numeric(frame["target_hit"], errors="coerce")
    labeled = outcomes.isin([0, 1])
    total_labeled = int(labeled.sum())
    total_successes = int((outcomes.loc[labeled] == 1).sum())
    overall_hit_rate = (
        100.0 * total_successes / total_labeled if total_labeled else None
    )

    single = _finite_feature_rows(frame, [feature])
    successes = single.loc[single["target_hit"] == 1, feature]
    failures = single.loc[single["target_hit"] == 0, feature]
    if single.empty:
        histogram_edges: list[float] = []
        success_distribution: list[float] = []
        failure_distribution: list[float] = []
        quantile_rows: list[dict[str, object]] = []
    else:
        minimum = float(single[feature].min())
        maximum = float(single[feature].max())
        if minimum == maximum:
            padding = max(abs(minimum) * 0.01, 0.5)
            edges = np.array([minimum - padding, maximum + padding])
        else:
            edges = np.linspace(minimum, maximum, int(bins) + 1)
        success_counts, _ = np.histogram(successes, bins=edges)
        failure_counts, _ = np.histogram(failures, bins=edges)
        success_distribution = (
            success_counts * 100.0 / len(successes)
            if len(successes)
            else success_counts
        ).tolist()
        failure_distribution = (
            failure_counts * 100.0 / len(failures) if len(failures) else failure_counts
        ).tolist()
        histogram_edges = edges.tolist()

        codes, ranges = _quantile_codes(single[feature], int(bins))
        quantile_rows = []
        for item in ranges:
            members = single.loc[codes == item["index"]]
            success_count = int((members["target_hit"] == 1).sum())
            count = len(members)
            quantile_rows.append(
                {
                    **item,
                    "successes": success_count,
                    "failures": count - success_count,
                    "count": count,
                    "hit_rate_pct": 100.0 * success_count / count,
                }
            )

    pair = _finite_feature_rows(frame, [x_feature, y_feature])
    heatmap_cells: list[dict[str, object]] = []
    x_ranges: list[dict[str, float | int | str]] = []
    y_ranges: list[dict[str, float | int | str]] = []
    if not pair.empty:
        x_codes, x_ranges = _quantile_codes(pair[x_feature], int(bins))
        y_codes, y_ranges = _quantile_codes(pair[y_feature], int(bins))
        for y_item in y_ranges:
            for x_item in x_ranges:
                members = pair.loc[
                    (x_codes == x_item["index"]) & (y_codes == y_item["index"])
                ]
                count = len(members)
                success_count = int((members["target_hit"] == 1).sum())
                observed_rate = 100.0 * success_count / count if count else None
                heatmap_cells.append(
                    {
                        "x_index": x_item["index"],
                        "y_index": y_item["index"],
                        "successes": success_count,
                        "failures": count - success_count,
                        "count": count,
                        "observed_hit_rate_pct": observed_rate,
                        "hit_rate_pct": (
                            observed_rate if count >= int(minimum_cell_count) else None
                        ),
                    }
                )

    catalog = [
        {"key": name, "label": RESEARCH_FEATURE_LABELS[name]}
        for name in RESEARCH_FEATURE_COLUMNS
        if name in frame.columns
    ]
    return {
        "feature_catalog": catalog,
        "overall": {
            "labeled_count": total_labeled,
            "successes": total_successes,
            "failures": total_labeled - total_successes,
            "hit_rate_pct": overall_hit_rate,
        },
        "single": {
            "feature": feature,
            "label": RESEARCH_FEATURE_LABELS[feature],
            "usable_count": len(single),
            "excluded_count": total_labeled - len(single),
            "success_count": len(successes),
            "failure_count": len(failures),
            "success_median": float(successes.median()) if len(successes) else None,
            "failure_median": float(failures.median()) if len(failures) else None,
            "median_difference": (
                float(successes.median() - failures.median())
                if len(successes) and len(failures)
                else None
            ),
            "histogram_edges": histogram_edges,
            "success_distribution_pct": success_distribution,
            "failure_distribution_pct": failure_distribution,
            "quantile_bins": quantile_rows,
        },
        "heatmap": {
            "x_feature": x_feature,
            "x_label": RESEARCH_FEATURE_LABELS[x_feature],
            "y_feature": y_feature,
            "y_label": RESEARCH_FEATURE_LABELS[y_feature],
            "usable_count": len(pair),
            "excluded_count": total_labeled - len(pair),
            "minimum_cell_count": int(minimum_cell_count),
            "x_bins": x_ranges,
            "y_bins": y_ranges,
            "cells": heatmap_cells,
        },
    }


def _causal_rsi(close: pd.Series, period: int) -> pd.Series:
    """Calculate Wilder-style RSI without centered cleaning or future data."""
    delta = close.diff()
    gains = delta.clip(lower=0)
    losses = delta.clip(upper=0).abs()
    avg_gains = gains.ewm(alpha=1 / period, adjust=False).mean()
    avg_losses = losses.ewm(alpha=1 / period, adjust=False).mean()
    relative_strength = avg_gains / avg_losses.replace(0, np.nan)
    result = 100.0 - (100.0 / (1.0 + relative_strength))
    result.loc[(avg_gains == 0) & (avg_losses == 0)] = 50.0
    result.loc[(avg_gains > 0) & (avg_losses == 0)] = 100.0
    result.iloc[:period] = np.nan
    return result


def _normalized_slope_series(
    values: pd.Series, *, indicator_period: int, window: int
) -> pd.Series:
    result = 100.0 * (values / values.shift(window) - 1.0) / window
    result.iloc[: indicator_period + window - 1] = np.nan
    return result


def _point_slope_series(values: pd.Series, *, period: int, window: int) -> pd.Series:
    result = (values - values.shift(window)) / window
    result.iloc[: period + window] = np.nan
    return result


def _rolling_regression_trend(
    values: pd.Series, *, indicator_period: int, window: int
) -> tuple[pd.Series, pd.Series]:
    slopes = pd.Series(np.nan, index=values.index, dtype=float)
    fits = pd.Series(np.nan, index=values.index, dtype=float)
    first_index = indicator_period + window - 1
    raw = values.to_numpy(dtype=float)
    for index in range(first_index, len(raw)):
        measurement = log_regression_trend(raw[index - window : index + 1])
        slopes.iloc[index] = measurement.slope_pct
        fits.iloc[index] = measurement.r_squared
    return slopes, fits


def prepare_research_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Return chronological OHLCV data plus point-in-time indicator slopes."""
    columns = {str(column).lower(): column for column in frame.columns}
    if "date" not in columns or "close" not in columns:
        return pd.DataFrame()

    result = pd.DataFrame(
        {
            "date": pd.to_datetime(frame[columns["date"]], errors="coerce"),
            "close": pd.to_numeric(frame[columns["close"]], errors="coerce"),
        }
    )
    for field in ("open", "high", "low", "volume"):
        if field in columns:
            result[field] = pd.to_numeric(frame[columns[field]], errors="coerce")
    result = (
        result.dropna(subset=["date"])
        .sort_values("date")
        .drop_duplicates(subset=["date"], keep="last")
        .reset_index(drop=True)
    )
    if result.empty:
        return result

    close = result["close"]
    rsi_21 = _causal_rsi(close, 21)
    result["rsi_21_slope_legacy_1d"] = rsi_21.diff()
    ema_values: dict[int, pd.Series] = {}
    for period in (20, 50, 200):
        ema_values[period] = close.ewm(span=period, adjust=False).mean()
        result[f"ema_{period}_slope_legacy_1d"] = ema_values[period].diff()

    for period, windows in {20: (5, 10, 20), 50: (10, 20), 200: (20, 50)}.items():
        for window in windows:
            result[f"ema_{period}_slope_pct_{window}"] = _normalized_slope_series(
                ema_values[period], indicator_period=period, window=window
            )
    for window in (5, 10, 20):
        result[f"rsi_21_point_slope_{window}"] = _point_slope_series(
            rsi_21, period=21, window=window
        )

    result["ema_20_slope_acceleration_5_20"] = (
        result["ema_20_slope_pct_5"] - result["ema_20_slope_pct_20"]
    )
    result["ema_50_slope_acceleration_10_20"] = (
        result["ema_50_slope_pct_10"] - result["ema_50_slope_pct_20"]
    )
    result["rsi_21_slope_acceleration_5_20"] = (
        result["rsi_21_point_slope_5"] - result["rsi_21_point_slope_20"]
    )

    for period, windows in {20: (10, 20), 50: (20,), 200: (20, 50)}.items():
        for window in windows:
            slope, fit = _rolling_regression_trend(
                ema_values[period], indicator_period=period, window=window
            )
            result[f"ema_{period}_reg_slope_pct_{window}"] = slope
            result[f"ema_{period}_reg_r_squared_{window}"] = fit
    return result


def analyze_ticker_windows(
    ticker: str,
    frame: pd.DataFrame,
    *,
    target_return_pct: float,
    max_window_days: int,
    history_years: int | None = 5,
    frame_is_prepared: bool = False,
    entry_interpreter: DSLXInterpreter | None = None,
    entry_strategy: str | None = None,
    window_progress_callback: Callable[[dict[str, int]], None] | None = None,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """Find non-overlapping successful windows for one ticker.

    A success resumes on the candle after the target candle. A complete miss
    resumes on the earliest lowest close in its forward window. The first
    incomplete window at the end of history is counted as unresolved and ends
    the ticker scan because every later starting candle is also incomplete.
    """
    if target_return_pct <= 0:
        raise ValueError("target_return_pct must be positive")
    if max_window_days < 1:
        raise ValueError("max_window_days must be at least one trading session")
    if history_years is not None and history_years < 1:
        raise ValueError("history_years must be positive or None")

    prepared = (
        frame.copy(deep=True) if frame_is_prepared else prepare_research_frame(frame)
    )
    stats = {
        "entry_matches": 0,
        "entry_cache_hits": 0,
        "entry_cache_misses": 0,
        "tickers_missing_entry_data": 0,
        "successful_windows": 0,
        "failed_windows": 0,
        "unresolved_windows": 0,
        "skipped_insufficient_history": 0,
    }
    if prepared.empty:
        columns = RESEARCH_COLUMNS + (
            [field[0] for field in entry_interpreter.entry_observation_fields()]
            if entry_interpreter is not None
            else []
        )
        return pd.DataFrame(columns=columns), stats

    latest_date = prepared["date"].iloc[-1]
    cutoff = (
        latest_date - pd.DateOffset(years=history_years)
        if history_years is not None
        else prepared["date"].iloc[0]
    )
    eligible = np.flatnonzero((prepared["date"] >= cutoff).to_numpy())
    if not len(eligible):
        columns = RESEARCH_COLUMNS + (
            [field[0] for field in entry_interpreter.entry_observation_fields()]
            if entry_interpreter is not None
            else []
        )
        return pd.DataFrame(columns=columns), stats

    entry_indexes: list[int] | None = None
    entry_observations: dict[int, dict[str, object]] = {}
    entry_columns = (
        [field[0] for field in entry_interpreter.entry_observation_fields()]
        if entry_interpreter is not None
        else []
    )
    result_columns = RESEARCH_COLUMNS + entry_columns
    if entry_interpreter is not None:
        if not {"open", "high", "low", "close", "volume"}.issubset(prepared.columns):
            stats["tickers_missing_entry_data"] = 1
            return pd.DataFrame(columns=result_columns), stats
        match_key = ENTRY_MATCH_CACHE.key(
            ticker, prepared, entry_interpreter, int(eligible[0])
        )
        cached_matches = ENTRY_MATCH_CACHE.get(match_key)
        if cached_matches is None:
            entry_indexes, entry_observations = (
                entry_interpreter.entry_endpoints_with_observations(
                    prepared, start_endpoint=int(eligible[0])
                )
            )
            ENTRY_MATCH_CACHE.put(match_key, entry_indexes, entry_observations)
            stats["entry_cache_misses"] = 1
        else:
            entry_indexes, entry_observations = cached_matches
            stats["entry_cache_hits"] = 1
        stats["entry_matches"] = len(entry_indexes)
        if not entry_indexes:
            return pd.DataFrame(columns=result_columns), stats

    close = prepared["close"].to_numpy(dtype=float)
    dates = prepared["date"].tolist()
    feature_columns = RESEARCH_FEATURE_COLUMNS
    rows: list[dict[str, Any]] = []
    start_index = int(eligible[0])
    last_index = len(prepared) - 1

    while start_index < last_index:
        if entry_indexes is not None:
            next_entry = bisect_left(entry_indexes, start_index)
            if next_entry >= len(entry_indexes):
                break
            start_index = entry_indexes[next_entry]
            if start_index >= last_index:
                break
        start_close = close[start_index]
        features = prepared.loc[start_index, feature_columns]
        # Never export a partial feature vector. The longest requirement is
        # EMA 200 with a 50-session trend window (250 finalized candles).
        if start_index + 1 < 250 or not np.isfinite(start_close) or start_close <= 0:
            stats["skipped_insufficient_history"] += 1
            start_index += 1
            continue
        if not np.isfinite(features.to_numpy(dtype=float)).all():
            stats["skipped_insufficient_history"] += 1
            start_index += 1
            continue

        window_end = start_index + max_window_days
        if window_end > last_index:
            stats["unresolved_windows"] += 1
            if window_progress_callback is not None:
                window_progress_callback(dict(stats))
            break

        forward_indexes = np.arange(start_index + 1, window_end + 1)
        forward_close = close[forward_indexes]
        valid = np.isfinite(forward_close) & (forward_close > 0)
        profit_pct = np.full(len(forward_close), np.nan, dtype=float)
        profit_pct[valid] = (forward_close[valid] / start_close - 1.0) * 100.0
        hits = np.flatnonzero(profit_pct >= target_return_pct)

        if len(hits):
            relative_hit = int(hits[0])
            target_index = int(forward_indexes[relative_hit])
            start_day = pd.Timestamp(dates[start_index])
            target_day = pd.Timestamp(dates[target_index])
            rows.append(
                {
                    "window_name": (
                        f"{str(ticker).upper()}_"
                        f"{start_day.strftime('%Y%m%d')}_"
                        f"{target_day.strftime('%Y%m%d')}"
                    ),
                    "ticker": str(ticker).upper(),
                    "entry_strategy": entry_strategy,
                    "outcome": "success",
                    "target_hit": 1,
                    "start_date": start_day.strftime("%Y-%m-%d"),
                    "window_end_date": target_day.strftime("%Y-%m-%d"),
                    "target_date": target_day.strftime("%Y-%m-%d"),
                    "start_close": round(float(start_close), 6),
                    "end_close": round(float(close[target_index]), 6),
                    "target_close": round(float(close[target_index]), 6),
                    "profit_pct": round(float(profit_pct[relative_hit]), 6),
                    "maximum_profit_pct": round(
                        max(0.0, float(np.nanmax(profit_pct[: relative_hit + 1]))), 6
                    ),
                    "maximum_drawdown_pct": round(
                        min(0.0, float(np.nanmin(profit_pct[: relative_hit + 1]))),
                        6,
                    ),
                    "days_to_target": target_index - start_index,
                    **{
                        column: round(float(features[column]), 8)
                        for column in feature_columns
                    },
                    **entry_observations.get(start_index, {}),
                }
            )
            stats["successful_windows"] += 1
            if window_progress_callback is not None:
                window_progress_callback(dict(stats))
            start_index = target_index + 1
            continue

        end_day = pd.Timestamp(dates[window_end])
        valid_profit = profit_pct[valid]
        end_profit = profit_pct[-1] if np.isfinite(profit_pct[-1]) else np.nan
        rows.append(
            {
                "window_name": (
                    f"{str(ticker).upper()}_"
                    f"{pd.Timestamp(dates[start_index]).strftime('%Y%m%d')}_"
                    f"{end_day.strftime('%Y%m%d')}"
                ),
                "ticker": str(ticker).upper(),
                "entry_strategy": entry_strategy,
                "outcome": "failure",
                "target_hit": 0,
                "start_date": pd.Timestamp(dates[start_index]).strftime("%Y-%m-%d"),
                "window_end_date": end_day.strftime("%Y-%m-%d"),
                "target_date": None,
                "start_close": round(float(start_close), 6),
                "end_close": (
                    round(float(close[window_end]), 6)
                    if np.isfinite(close[window_end])
                    else None
                ),
                "target_close": None,
                "profit_pct": (
                    round(float(end_profit), 6) if np.isfinite(end_profit) else None
                ),
                "maximum_profit_pct": (
                    round(max(0.0, float(np.nanmax(valid_profit))), 6)
                    if len(valid_profit)
                    else None
                ),
                "maximum_drawdown_pct": (
                    round(min(0.0, float(np.nanmin(valid_profit))), 6)
                    if len(valid_profit)
                    else None
                ),
                "days_to_target": None,
                **{
                    column: round(float(features[column]), 8)
                    for column in feature_columns
                },
                **entry_observations.get(start_index, {}),
            }
        )
        stats["failed_windows"] += 1
        if window_progress_callback is not None:
            window_progress_callback(dict(stats))
        valid_offsets = np.flatnonzero(valid)
        if not len(valid_offsets):
            start_index += 1
            continue
        # np.argmin returns the first tied value, which makes dmin stable.
        relative_minimum = int(valid_offsets[np.argmin(forward_close[valid])])
        start_index = int(forward_indexes[relative_minimum])

    return pd.DataFrame(rows, columns=result_columns), stats


def run_sliding_window_research(
    frames: Mapping[str, pd.DataFrame],
    *,
    target_return_pct: float,
    max_window_days: int,
    history_years: int | None = 5,
    entry_interpreter: DSLXInterpreter | None = None,
    entry_strategy: str | None = None,
    progress_callback: Callable[[str, int, int], None] | None = None,
) -> tuple[pd.DataFrame, dict[str, int | float]]:
    """Analyze a ticker/frame mapping and aggregate rows and counters."""
    all_rows: list[pd.DataFrame] = []
    totals: dict[str, int | float] = {
        "entry_matches": 0,
        "entry_cache_hits": 0,
        "entry_cache_misses": 0,
        "tickers_missing_entry_data": 0,
        "tickers_scanned": 0,
        "tickers_with_data": 0,
        "successful_windows": 0,
        "failed_windows": 0,
        "unresolved_windows": 0,
        "skipped_insufficient_history": 0,
    }
    items = list(frames.items())
    for completed, (ticker, frame) in enumerate(items, start=1):
        result, stats = analyze_ticker_windows(
            ticker,
            frame,
            target_return_pct=target_return_pct,
            max_window_days=max_window_days,
            history_years=history_years,
            entry_interpreter=entry_interpreter,
            entry_strategy=entry_strategy,
        )
        totals["tickers_scanned"] += 1
        if frame is not None and not frame.empty:
            totals["tickers_with_data"] += 1
        for key, value in stats.items():
            totals[key] += int(value)
        if not result.empty:
            all_rows.append(result)
        if progress_callback is not None:
            progress_callback(str(ticker).upper(), completed, len(items))

    combined = (
        pd.concat(all_rows, ignore_index=True)
        if all_rows
        else pd.DataFrame(
            columns=RESEARCH_COLUMNS
            + (
                [field[0] for field in entry_interpreter.entry_observation_fields()]
                if entry_interpreter is not None
                else []
            )
        )
    )
    hit_days = combined.loc[combined["target_hit"] == 1, "days_to_target"]
    totals["median_days_to_target"] = (
        round(float(hit_days.median()), 2) if not hit_days.empty else 0.0
    )
    return combined, totals
