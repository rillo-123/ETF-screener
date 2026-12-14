"""Entry and target-touch rules shared by Kronos research and tests."""

from __future__ import annotations

import numpy as np
import pandas as pd

FRICTION = 0.0015


def target_price(entry: float, profit_pct: float, friction: float = FRICTION) -> float:
    """Sale price needed for the requested net gain after two-sided friction."""
    return entry * (1 + friction) * (1 + profit_pct / 100) / (1 - friction)


def net_return_pct(
    entry: float, exit_price: float, friction: float = FRICTION
) -> float:
    """Net round-trip return from buying at entry and selling at exit_price."""
    return 100 * (exit_price * (1 - friction) / (entry * (1 + friction)) - 1)


def path_scores(
    forecasts: list[pd.DataFrame], profit_pct: float
) -> tuple[float, float]:
    """Fractions of generated paths touching target and profiting at deadline."""
    return score_path_summaries(summarize_paths(forecasts), profit_pct)


def summarize_paths(forecasts: list[pd.DataFrame]) -> np.ndarray:
    """Keep the three prices needed to rescore each path for any profit target."""
    return np.array(
        [
            (
                float(path.iloc[0].open),
                np.fmax.reduce(path.high.to_numpy(dtype=float), initial=-np.inf),
                float(path.iloc[-1].close),
            )
            for path in forecasts
        ],
        dtype="<f8",
    )


def score_path_summaries(prices: np.ndarray, profit_pct: float) -> tuple[float, float]:
    if not len(prices):
        raise ValueError("No Kronos paths were generated")
    touches = 0
    profitable_deadlines = 0
    for entry, high, deadline_close in prices:
        if entry <= 0 or not np.isfinite(entry):
            continue
        touches += bool(high >= target_price(entry, profit_pct))
        profitable_deadlines += bool(
            np.isfinite(deadline_close) and net_return_pct(entry, deadline_close) > 0
        )
    return touches / len(prices), profitable_deadlines / len(prices)


def realized_outcome(
    frame: pd.DataFrame, signal_index: int, profit_pct: float, days: int
) -> dict:
    """Buy at the next open and check target touches through the deadline."""
    first = signal_index + 1
    end = first + days
    incomplete = {
        "complete": False,
        "hit": None,
        "profit_at_deadline": None,
        "net_return_at_deadline_pct": None,
        "entry_date": None,
        "deadline": None,
    }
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
    net_return = net_return_pct(entry, float(frame.iloc[end - 1].Close))
    return {
        "complete": True,
        "hit": int(len(hit_indexes) > 0),
        "profit_at_deadline": int(net_return > 0),
        "net_return_at_deadline_pct": net_return,
        "entry_date": str(frame.iloc[first].Date.date()),
        "deadline": str(frame.iloc[end - 1].Date.date()),
        "first_hit_day": int(hit_indexes[0] + 1) if len(hit_indexes) else None,
    }
