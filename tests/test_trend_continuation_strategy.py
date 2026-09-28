from pathlib import Path

import numpy as np
import pandas as pd

from ETF_screener.dslx import DSLXInterpreter

STRATEGY_PATH = (
    Path(__file__).parents[1] / "strategies" / "dslx" / "ha_trend_continuation.dslx"
)


def _strategy() -> DSLXInterpreter:
    return DSLXInterpreter.from_program(STRATEGY_PATH.read_text(encoding="utf-8"))


def _continuation_frame(*, daily_trend: float = 0.0015) -> pd.DataFrame:
    sessions = 301
    index = np.arange(sessions)
    close = 100 * np.exp(index * daily_trend) * (1 + 0.02 * np.sin(index / 3))
    open_ = np.r_[close[0] * 0.999, close[:-1]]
    high = np.maximum(open_, close) * 1.015
    low = np.minimum(open_, close) * 0.985
    volume = np.full(sessions, 2_000_000.0)

    # A three-session pause ending in a controlled pullback, followed by a
    # high-volume continuation candle.
    anchor = close[-6]
    for offset, row in enumerate(range(sessions - 5, sessions - 2)):
        close[row] = anchor * (1 - 0.01 * (offset + 1) / 3)
        open_[row] = close[row - 1]
        high[row] = max(open_[row], close[row]) * 1.002
        low[row] = min(open_[row], close[row]) * 0.998
    open_[-2] = close[-3]
    close[-2] = close[-3] * 1.06
    high[-2] = max(open_[-2], close[-2]) * 1.002
    low[-2] = min(open_[-2], close[-2]) * 0.998
    open_[-1] = close[-2]
    close[-1] = close[-2] * 1.005
    high[-1] = max(open_[-1], close[-1]) * 1.002
    low[-1] = min(open_[-1], close[-1]) * 0.998
    volume[-2] = 3_000_000.0
    volume[-1] = 3_000_000.0

    return pd.DataFrame(
        {
            "Open": open_,
            "High": high,
            "Low": low,
            "Close": close,
            "Volume": volume,
        }
    )


def test_trend_continuation_requires_an_established_trend_before_recovery():
    strategy = _strategy()
    continuation = _continuation_frame()

    assert strategy.strategy.name == "ha_trend_continuation"
    assert strategy.strategy.candle_style == "heikin_ashi"
    assert strategy.strategy.entry_struct == (
        "pullback",
        "continuation",
        "follow_through",
    )
    assert strategy.matches_entry(continuation)
    assert not strategy.matches_entry(continuation.iloc[:-1])
    assert not strategy.matches_entry(_continuation_frame(daily_trend=0.0))


def test_trend_continuation_is_explicitly_entry_only():
    strategy = _strategy()

    assert strategy.strategy.exit_struct == ()
    assert not strategy.matches_exit(_continuation_frame())
