"""Independent, causal datasets for discovering patterns around DSLX entries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, cast

import numpy as np
import pandas as pd

from ETF_screener.dslx import Candle, CandleSeries, DSLXInterpreter, IndicatorValue
from ETF_screener.sliding_window_research import prepare_research_frame

CAUSAL_FEATURE_COLUMNS = (
    "close_to_ema20_pct",
    "close_to_ema50_pct",
    "close_to_ema200_pct",
    "ema20_to_ema50_pct",
    "ema50_to_ema200_pct",
    "ema20_slope_pct_5",
    "ema20_slope_pct_10",
    "ema20_slope_pct_20",
    "ema50_slope_pct_10",
    "ema50_slope_pct_20",
    "ema200_slope_pct_20",
    "ema200_slope_pct_50",
    "ema20_trend_slope_pct_20",
    "ema20_trend_r_squared_20",
    "ema50_trend_slope_pct_40",
    "ema50_trend_r_squared_40",
    "rsi21",
    "rsi21_slope_pct_3",
    "atr14_pct",
    "volume_ratio_20",
    "continuation_rsi21",
    "continuation_rsi21_slope_pct_3",
    "continuation_atr14_pct",
    "continuation_volume_ratio_20",
    "follow_through_gain_pct",
    "three_candle_gain_pct",
    "body_pct",
    "range_pct",
)


@dataclass(frozen=True)
class PurgedChronologicalSplit:
    discovery: pd.DataFrame
    validation: pd.DataFrame
    purged: pd.DataFrame


def _finite_or_nan(calculation) -> float:
    try:
        value = float(calculation())
    except (ArithmeticError, IndexError, TypeError, ValueError):
        return float("nan")
    return value if np.isfinite(value) else float("nan")


def _ratio_pct(numerator: float, denominator: float) -> float:
    if not np.isfinite(numerator) or not np.isfinite(denominator) or denominator == 0:
        return float("nan")
    return 100.0 * (numerator / denominator - 1.0)


def _ema_indicator(candle: Candle, period: int) -> IndicatorValue | None:
    try:
        return cast(IndicatorValue, candle.ema("close", period))
    except (ArithmeticError, IndexError, TypeError, ValueError):
        return None


def _candle_features(candle: Candle) -> dict[str, float]:
    ema20_indicator = _ema_indicator(candle, 20)
    ema50_indicator = _ema_indicator(candle, 50)
    ema200_indicator = _ema_indicator(candle, 200)
    ema20 = float(ema20_indicator) if ema20_indicator is not None else float("nan")
    ema50 = float(ema50_indicator) if ema50_indicator is not None else float("nan")
    ema200 = float(ema200_indicator) if ema200_indicator is not None else float("nan")
    trend20 = None
    trend50 = None
    try:
        if ema20_indicator is not None:
            trend20 = candle.trend(ema20_indicator, 20)
    except (ArithmeticError, IndexError, TypeError, ValueError):
        pass
    try:
        if ema50_indicator is not None:
            trend50 = candle.trend(ema50_indicator, 40)
    except (ArithmeticError, IndexError, TypeError, ValueError):
        pass
    return {
        "close_to_ema20_pct": _ratio_pct(candle.close, ema20),
        "close_to_ema50_pct": _ratio_pct(candle.close, ema50),
        "close_to_ema200_pct": _ratio_pct(candle.close, ema200),
        "ema20_to_ema50_pct": _ratio_pct(ema20, ema50),
        "ema50_to_ema200_pct": _ratio_pct(ema50, ema200),
        "ema20_slope_pct_5": _finite_or_nan(
            lambda: candle.slope(cast(IndicatorValue, ema20_indicator), 5)
        ),
        "ema20_slope_pct_10": _finite_or_nan(
            lambda: candle.slope(cast(IndicatorValue, ema20_indicator), 10)
        ),
        "ema20_slope_pct_20": _finite_or_nan(
            lambda: candle.slope(cast(IndicatorValue, ema20_indicator), 20)
        ),
        "ema50_slope_pct_10": _finite_or_nan(
            lambda: candle.slope(cast(IndicatorValue, ema50_indicator), 10)
        ),
        "ema50_slope_pct_20": _finite_or_nan(
            lambda: candle.slope(cast(IndicatorValue, ema50_indicator), 20)
        ),
        "ema200_slope_pct_20": _finite_or_nan(
            lambda: candle.slope(cast(IndicatorValue, ema200_indicator), 20)
        ),
        "ema200_slope_pct_50": _finite_or_nan(
            lambda: candle.slope(cast(IndicatorValue, ema200_indicator), 50)
        ),
        "ema20_trend_slope_pct_20": (
            float(trend20.slope_pct) if trend20 is not None else float("nan")
        ),
        "ema20_trend_r_squared_20": (
            float(trend20.r_squared) if trend20 is not None else float("nan")
        ),
        "ema50_trend_slope_pct_40": (
            float(trend50.slope_pct) if trend50 is not None else float("nan")
        ),
        "ema50_trend_r_squared_40": (
            float(trend50.r_squared) if trend50 is not None else float("nan")
        ),
        "rsi21": _finite_or_nan(lambda: candle.rsi(21)),
        "rsi21_slope_pct_3": _finite_or_nan(lambda: candle.slope(candle.rsi(21), 3)),
        "atr14_pct": _finite_or_nan(lambda: 100.0 * candle.atr(14) / candle.close),
        "volume_ratio_20": _finite_or_nan(
            lambda: candle.volume / candle.volume_ema(20)
        ),
        "body_pct": _finite_or_nan(
            lambda: 100.0 * abs(candle.close - candle.open) / candle.close
        ),
        "range_pct": _finite_or_nan(
            lambda: 100.0 * (candle.high - candle.low) / candle.close
        ),
    }


def causal_feature_snapshot(series: CandleSeries, endpoint: int) -> dict[str, float]:
    """Return entry-time features using only the endpoint and prior candles."""
    follow_through = series.candle_at(endpoint)
    continuation = follow_through.previous(1)
    ema_touch = follow_through.previous(2)
    features = _candle_features(follow_through)
    features.update(
        {
            "continuation_rsi21": _finite_or_nan(lambda: continuation.rsi(21)),
            "continuation_rsi21_slope_pct_3": _finite_or_nan(
                lambda: continuation.slope(continuation.rsi(21), 3)
            ),
            "continuation_atr14_pct": _finite_or_nan(
                lambda: 100.0 * continuation.atr(14) / continuation.close
            ),
            "continuation_volume_ratio_20": _finite_or_nan(
                lambda: continuation.volume / continuation.volume_ema(20)
            ),
            "follow_through_gain_pct": _ratio_pct(
                follow_through.close, continuation.close
            ),
            "three_candle_gain_pct": _ratio_pct(follow_through.close, ema_touch.close),
        }
    )
    return {
        column: features.get(column, float("nan")) for column in CAUSAL_FEATURE_COLUMNS
    }


def _label_outcome(
    prepared: pd.DataFrame,
    endpoint: int,
    *,
    target_return_pct: float,
    horizon_sessions: int,
) -> dict[str, object]:
    close = prepared["close"].to_numpy(dtype=float)
    dates = pd.to_datetime(prepared["date"])
    last_index = len(prepared) - 1
    outcome_end = min(endpoint + horizon_sessions, last_index)
    base = {
        "outcome_start_date": (
            dates.iloc[endpoint + 1].strftime("%Y-%m-%d")
            if endpoint < last_index
            else None
        ),
        "outcome_end_date": dates.iloc[outcome_end].strftime("%Y-%m-%d"),
        "outcome_start_endpoint": endpoint + 1,
        "outcome_end_endpoint": outcome_end,
    }
    if endpoint + horizon_sessions > last_index:
        return {
            **base,
            "outcome": "unresolved",
            "target_hit": pd.NA,
            "target_date": None,
            "days_to_target": pd.NA,
            "maximum_profit_pct": pd.NA,
            "maximum_drawdown_pct": pd.NA,
        }

    entry_close = float(close[endpoint])
    forward = close[endpoint + 1 : endpoint + horizon_sessions + 1]
    returns = (forward / entry_close - 1.0) * 100.0
    hits = np.flatnonzero(returns >= target_return_pct)
    hit = bool(len(hits))
    hit_offset = int(hits[0]) if hit else None
    return {
        **base,
        "outcome": "success" if hit else "failure",
        "target_hit": int(hit),
        "target_date": (
            dates.iloc[endpoint + 1 + hit_offset].strftime("%Y-%m-%d")
            if hit_offset is not None
            else None
        ),
        "days_to_target": hit_offset + 1 if hit_offset is not None else pd.NA,
        "maximum_profit_pct": float(np.nanmax(returns)),
        "maximum_drawdown_pct": float(np.nanmin(returns)),
    }


def build_independent_match_dataset(
    ticker: str,
    frame: pd.DataFrame,
    *,
    entry_interpreter: DSLXInterpreter,
    target_return_pct: float = 15.0,
    horizon_sessions: int = 30,
    history_years: int | None = 5,
    frame_is_prepared: bool = False,
) -> pd.DataFrame:
    """Label every DSLX match independently without traversal restart rules."""
    if target_return_pct <= 0:
        raise ValueError("target_return_pct must be positive")
    if horizon_sessions < 1:
        raise ValueError("horizon_sessions must be positive")
    prepared = (
        frame.copy(deep=True) if frame_is_prepared else prepare_research_frame(frame)
    )
    if prepared.empty:
        return pd.DataFrame()
    cutoff = (
        prepared["date"].iloc[-1] - pd.DateOffset(years=history_years)
        if history_years is not None
        else prepared["date"].iloc[0]
    )
    eligible = np.flatnonzero((prepared["date"] >= cutoff).to_numpy())
    if not len(eligible):
        return pd.DataFrame()
    endpoints, observations = entry_interpreter.entry_endpoints_with_observations(
        prepared, start_endpoint=int(eligible[0])
    )
    series = CandleSeries(prepared, style=entry_interpreter.strategy.candle_style)
    rows = []
    for endpoint in endpoints:
        entry_date = pd.Timestamp(prepared["date"].iloc[endpoint]).strftime("%Y-%m-%d")
        row = {
            "ticker": str(ticker).upper(),
            "entry_date": entry_date,
            "entry_endpoint": endpoint,
            "entry_close": float(prepared["close"].iloc[endpoint]),
            "target_return_pct": float(target_return_pct),
            "horizon_sessions": int(horizon_sessions),
            **_label_outcome(
                prepared,
                endpoint,
                target_return_pct=target_return_pct,
                horizon_sessions=horizon_sessions,
            ),
            **causal_feature_snapshot(series, endpoint),
            **observations.get(endpoint, {}),
        }
        rows.append(row)
    return pd.DataFrame(rows)


def build_independent_dataset(
    frames: Mapping[str, pd.DataFrame],
    *,
    entry_interpreter: DSLXInterpreter,
    target_return_pct: float = 15.0,
    horizon_sessions: int = 30,
    history_years: int | None = 5,
) -> tuple[pd.DataFrame, dict[str, int | float]]:
    """Build and reconcile an independent-match dataset for multiple tickers."""
    parts = []
    for ticker, frame in frames.items():
        part = build_independent_match_dataset(
            ticker,
            frame,
            entry_interpreter=entry_interpreter,
            target_return_pct=target_return_pct,
            horizon_sessions=horizon_sessions,
            history_years=history_years,
        )
        if not part.empty:
            parts.append(part)
    dataset = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    stats = summarize_outcomes(dataset)
    stats["tickers_scanned"] = len(frames)
    stats["tickers_with_matches"] = (
        int(dataset["ticker"].nunique()) if not dataset.empty else 0
    )
    return dataset, stats


def summarize_outcomes(dataset: pd.DataFrame) -> dict[str, int | float]:
    """Return counters that reconcile every independent match exactly."""
    if dataset.empty:
        return {
            "raw_matches": 0,
            "resolved_outcomes": 0,
            "successful_outcomes": 0,
            "failed_outcomes": 0,
            "unresolved_outcomes": 0,
            "hit_rate_pct": 0.0,
        }
    counts = dataset["outcome"].value_counts()
    success = int(counts.get("success", 0))
    failure = int(counts.get("failure", 0))
    unresolved = int(counts.get("unresolved", 0))
    resolved = success + failure
    if len(dataset) != resolved + unresolved:
        raise ValueError("Independent outcome counters do not reconcile")
    return {
        "raw_matches": len(dataset),
        "resolved_outcomes": resolved,
        "successful_outcomes": success,
        "failed_outcomes": failure,
        "unresolved_outcomes": unresolved,
        "hit_rate_pct": round(100.0 * success / resolved, 2) if resolved else 0.0,
    }


def purged_chronological_split(
    dataset: pd.DataFrame, *, validation_start: str | pd.Timestamp
) -> PurgedChronologicalSplit:
    """Split resolved labels without allowing intervals to cross the boundary."""
    resolved = dataset.loc[dataset["outcome"].isin(["success", "failure"])].copy()
    entry_dates = pd.to_datetime(resolved["entry_date"])
    outcome_end_dates = pd.to_datetime(resolved["outcome_end_date"])
    boundary = pd.Timestamp(validation_start)
    discovery_mask = outcome_end_dates < boundary
    validation_mask = entry_dates >= boundary
    purged_mask = ~(discovery_mask | validation_mask)
    return PurgedChronologicalSplit(
        discovery=resolved.loc[discovery_mask].reset_index(drop=True),
        validation=resolved.loc[validation_mask].reset_index(drop=True),
        purged=resolved.loc[purged_mask].reset_index(drop=True),
    )


def compare_features(
    dataset: pd.DataFrame,
    *,
    feature_columns: tuple[str, ...] = CAUSAL_FEATURE_COLUMNS,
) -> pd.DataFrame:
    """Compare causal feature distributions for resolved successes and failures."""
    resolved = dataset.loc[dataset["outcome"].isin(["success", "failure"])]
    rows = []
    for feature in feature_columns:
        failure = pd.to_numeric(
            resolved.loc[resolved["outcome"] == "failure", feature], errors="coerce"
        ).dropna()
        success = pd.to_numeric(
            resolved.loc[resolved["outcome"] == "success", feature], errors="coerce"
        ).dropna()
        combined = pd.concat([failure, success], ignore_index=True)
        pooled_std = float(combined.std(ddof=1)) if len(combined) > 1 else float("nan")
        mean_difference = (
            float(success.mean() - failure.mean())
            if len(success) and len(failure)
            else float("nan")
        )
        rows.append(
            {
                "feature": feature,
                "failure_count": len(failure),
                "success_count": len(success),
                "missing_count": int(resolved[feature].isna().sum()),
                "failure_median": float(failure.median()) if len(failure) else np.nan,
                "success_median": float(success.median()) if len(success) else np.nan,
                "median_difference": (
                    float(success.median() - failure.median())
                    if len(success) and len(failure)
                    else np.nan
                ),
                "standardized_mean_difference": (
                    mean_difference / pooled_std
                    if np.isfinite(pooled_std) and pooled_std > 0
                    else np.nan
                ),
            }
        )
    return pd.DataFrame(rows)
