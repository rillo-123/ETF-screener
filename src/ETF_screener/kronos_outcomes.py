"""Entry and target-touch rules shared by Kronos research and tests."""

from __future__ import annotations

import numpy as np
import pandas as pd

FRICTION = 0.0015


def target_price(entry: float, profit_pct: float, friction: float = FRICTION) -> float:
    """Sale price needed for the requested net gain after two-sided friction."""
    return entry * (1 + friction) * (1 + profit_pct / 100) / (1 - friction)


def realized_outcome(
    frame: pd.DataFrame, signal_index: int, profit_pct: float, days: int
) -> dict:
    """Buy at the next open and check target touches through the deadline."""
    first = signal_index + 1
    end = first + days
    incomplete = {"complete": False, "hit": None, "entry_date": None, "deadline": None}
    if end > len(frame):
        return incomplete
    closes = frame.iloc[signal_index:end].Close.to_numpy(dtype=float)
    if np.any(closes <= 0) or not np.all(np.isfinite(closes)):
        return incomplete
    ratios = closes[1:] / closes[:-1]
    if np.any((ratios >= 5) | (ratios <= 0.2)):
        return incomplete
    entry = float(frame.iloc[first].Open)
    highs = frame.iloc[first:end].High.to_numpy(dtype=float)
    if entry <= 0 or not np.isfinite(entry) or not np.all(np.isfinite(highs)):
        return incomplete
    future_open = frame.iloc[first:end].Open.to_numpy(dtype=float)
    future_close = closes[1:]
    if (
        np.any(future_open <= 0)
        or not np.all(np.isfinite(future_open))
        or np.any(highs >= 5 * np.maximum(future_open, future_close))
    ):
        return incomplete
    hit_indexes = np.flatnonzero(highs >= target_price(entry, profit_pct))
    return {
        "complete": True,
        "hit": int(len(hit_indexes) > 0),
        "entry_date": str(frame.iloc[first].Date.date()),
        "deadline": str(frame.iloc[end - 1].Date.date()),
        "first_hit_day": int(hit_indexes[0] + 1) if len(hit_indexes) else None,
    }
