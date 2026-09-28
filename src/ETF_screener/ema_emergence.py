"""Causal EMA-channel emergence events for exploratory strategy research."""

from __future__ import annotations

from collections.abc import Callable, Mapping

import numpy as np
import pandas as pd

from ETF_screener.dslx import CandleSeries
from ETF_screener.sliding_window_research import prepare_research_frame


def find_emergence_journeys(
    heikin_ashi: pd.DataFrame, *, period: int = 20
) -> list[tuple[int, int]]:
    """Return causal ``(start, completion)`` journeys through an EMA channel.

    A start is the latest candle whose high is below EMA(low).  Completion is
    the first later candle whose low is above EMA(high).  Another start before
    completion resets the journey, exactly as specified by Issue-020.
    """
    if period < 1:
        raise ValueError("period must be positive")
    if not {"high", "low"}.issubset(heikin_ashi.columns):
        raise ValueError("heikin_ashi must contain high and low columns")
    high = pd.to_numeric(heikin_ashi["high"], errors="coerce")
    low = pd.to_numeric(heikin_ashi["low"], errors="coerce")
    ema_low = low.ewm(span=period, adjust=False, min_periods=period).mean()
    ema_high = high.ewm(span=period, adjust=False, min_periods=period).mean()
    journeys: list[tuple[int, int]] = []
    active_start: int | None = None
    for index in range(period - 1, len(heikin_ashi)):
        if not np.isfinite(ema_low.iloc[index]) or not np.isfinite(
            ema_high.iloc[index]
        ):
            continue
        if high.iloc[index] < ema_low.iloc[index]:
            active_start = index
            continue
        if (
            active_start is not None
            and index > active_start
            and low.iloc[index] > ema_high.iloc[index]
        ):
            journeys.append((active_start, index))
            active_start = None
    return journeys


def _label_outcome(
    prepared: pd.DataFrame,
    endpoint: int,
    *,
    target_return_pct: float,
    horizon_sessions: int,
) -> dict[str, object]:
    close = prepared["close"].to_numpy(dtype=float)
    last_index = len(prepared) - 1
    outcome_end = min(endpoint + horizon_sessions, last_index)
    base: dict[str, object] = {
        "outcome_end_endpoint": outcome_end,
        "outcome_end_date": pd.Timestamp(prepared["date"].iloc[outcome_end]).strftime(
            "%Y-%m-%d"
        ),
    }
    if endpoint + horizon_sessions > last_index:
        return {
            **base,
            "outcome": "unresolved",
            "target_hit": pd.NA,
            "target_endpoint": pd.NA,
            "target_date": None,
            "days_to_target": pd.NA,
            "minimum_close_endpoint": pd.NA,
            "maximum_profit_pct": pd.NA,
            "maximum_drawdown_pct": pd.NA,
        }
    entry_close = float(close[endpoint])
    forward = close[endpoint + 1 : endpoint + horizon_sessions + 1]
    returns = 100.0 * (forward / entry_close - 1.0)
    hits = np.flatnonzero(returns >= target_return_pct)
    hit_offset = int(hits[0]) if len(hits) else None
    target_endpoint = endpoint + 1 + hit_offset if hit_offset is not None else None
    minimum_offset = int(np.nanargmin(forward))
    return {
        **base,
        "outcome": "success" if hit_offset is not None else "failure",
        "target_hit": int(hit_offset is not None),
        "target_endpoint": target_endpoint if target_endpoint is not None else pd.NA,
        "target_date": (
            pd.Timestamp(prepared["date"].iloc[target_endpoint]).strftime("%Y-%m-%d")
            if target_endpoint is not None
            else None
        ),
        "days_to_target": hit_offset + 1 if hit_offset is not None else pd.NA,
        "minimum_close_endpoint": endpoint + 1 + minimum_offset,
        "maximum_profit_pct": float(np.nanmax(returns)),
        "maximum_drawdown_pct": float(np.nanmin(returns)),
    }


def build_emergence_dataset(
    ticker: str,
    frame: pd.DataFrame,
    *,
    target_return_pct: float = 13.0,
    horizon_sessions: int = 30,
    history_years: int | None = 5,
    frame_is_prepared: bool = False,
) -> pd.DataFrame:
    """Build independently labelled EMA-20 emergence events for one ticker."""
    if target_return_pct <= 0:
        raise ValueError("target_return_pct must be positive")
    if horizon_sessions < 1:
        raise ValueError("horizon_sessions must be positive")
    prepared = (
        frame.copy(deep=True) if frame_is_prepared else prepare_research_frame(frame)
    )
    if prepared.empty or not {
        "date",
        "open",
        "high",
        "low",
        "close",
        "volume",
    }.issubset(prepared.columns):
        return pd.DataFrame()
    series = CandleSeries(prepared, style="heikin_ashi")
    heikin_ashi = series.frame
    journeys = find_emergence_journeys(heikin_ashi)
    latest = pd.Timestamp(prepared["date"].iloc[-1])
    cutoff = (
        latest - pd.DateOffset(years=history_years)
        if history_years is not None
        else pd.Timestamp(prepared["date"].iloc[0])
    )
    volume_ema = (
        pd.to_numeric(heikin_ashi["volume"])
        .ewm(span=20, adjust=False, min_periods=20)
        .mean()
    )
    rows: list[dict[str, object]] = []
    for start, endpoint in journeys:
        endpoint_date = pd.Timestamp(prepared["date"].iloc[endpoint])
        if endpoint_date < cutoff:
            continue
        segment = heikin_ashi.iloc[start : endpoint + 1]
        green = segment["close"].to_numpy(dtype=float) > segment["open"].to_numpy(
            dtype=float
        )
        closes = segment["close"].to_numpy(dtype=float)
        opens = segment["open"].to_numpy(dtype=float)
        transitions = endpoint - start
        completion_volume_ratio = (
            float(heikin_ashi["volume"].iloc[endpoint] / volume_ema.iloc[endpoint])
            if np.isfinite(volume_ema.iloc[endpoint]) and volume_ema.iloc[endpoint] > 0
            else float("nan")
        )
        rows.append(
            {
                "ticker": str(ticker).upper(),
                "start_date": pd.Timestamp(prepared["date"].iloc[start]).strftime(
                    "%Y-%m-%d"
                ),
                "entry_date": endpoint_date.strftime("%Y-%m-%d"),
                "start_endpoint": start,
                "entry_endpoint": endpoint,
                "journey_sessions": transitions,
                "journey_candles": transitions + 1,
                "green_candles": int(green.sum()),
                "green_share": float(green.mean()),
                "up_close_share": (
                    float((np.diff(closes) > 0).mean()) if transitions else 0.0
                ),
                "up_open_share": (
                    float((np.diff(opens) > 0).mean()) if transitions else 0.0
                ),
                "completion_green": bool(green[-1]),
                "completion_volume_ratio_20": completion_volume_ratio,
                "journey_close_gain_pct": float(100.0 * (closes[-1] / closes[0] - 1.0)),
                "entry_close": float(prepared["close"].iloc[endpoint]),
                "target_return_pct": float(target_return_pct),
                "horizon_sessions": int(horizon_sessions),
                **_label_outcome(
                    prepared,
                    endpoint,
                    target_return_pct=target_return_pct,
                    horizon_sessions=horizon_sessions,
                ),
            }
        )
    return pd.DataFrame(rows)


CandidatePredicate = Callable[[pd.DataFrame], pd.Series]


def candidate_predicates() -> Mapping[str, CandidatePredicate]:
    """Return the complete, predeclared Issue-020 subgroup search."""
    return {
        "all_emergence": lambda frame: pd.Series(True, index=frame.index),
        "duration_1_3": lambda frame: frame["journey_sessions"].between(1, 3),
        "duration_4_7": lambda frame: frame["journey_sessions"].between(4, 7),
        "duration_8_plus": lambda frame: frame["journey_sessions"] >= 8,
        "completion_green": lambda frame: frame["completion_green"].astype(bool),
        "green_share_ge_75": lambda frame: frame["green_share"] >= 0.75,
        "up_close_share_ge_75": lambda frame: frame["up_close_share"] >= 0.75,
        "completion_volume_ge_ema20": lambda frame: frame["completion_volume_ratio_20"]
        >= 1.0,
        "completion_green_and_volume": lambda frame: frame["completion_green"].astype(
            bool
        )
        & (frame["completion_volume_ratio_20"] >= 1.0),
    }


def select_candidate(dataset: pd.DataFrame, name: str) -> pd.DataFrame:
    predicates = candidate_predicates()
    if name not in predicates:
        raise KeyError(f"Unknown emergence candidate: {name}")
    if dataset.empty:
        return dataset.copy()
    return dataset.loc[predicates[name](dataset)].copy().reset_index(drop=True)


def normal_traversal(dataset: pd.DataFrame) -> pd.DataFrame:
    """Apply the project's success/failure restart semantics to event rows."""
    if dataset.empty:
        return dataset.copy()
    selected: list[pd.Series] = []
    for _ticker, group in dataset.groupby("ticker", sort=True):
        ordered = group.sort_values("entry_endpoint")
        pointer = 0
        for _, row in ordered.iterrows():
            endpoint = int(row["entry_endpoint"])
            if endpoint < pointer:
                continue
            selected.append(row)
            if row["outcome"] == "unresolved":
                break
            if row["outcome"] == "success":
                pointer = int(row["target_endpoint"]) + 1
            else:
                pointer = int(row["minimum_close_endpoint"])
    return pd.DataFrame(selected).reset_index(drop=True)
