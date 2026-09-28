from pathlib import Path

import numpy as np
import pandas as pd

from ETF_screener.dslx import DSLXInterpreter

ROOT = Path(__file__).parents[1]
BASELINE_PATH = ROOT / "strategies" / "dslx" / "ha_trend_continuation2.dslx"
TIGHTENED_PATH = ROOT / "strategies" / "dslx" / "ha_trend_continuation_tightened.dslx"


def _load(path: Path) -> DSLXInterpreter:
    return DSLXInterpreter.from_program(path.read_text(encoding="utf-8"))


def _continuation_frame(*, period: int, second_gain: float, third_gain: float):
    sessions = 300
    index = np.arange(sessions)
    close = 100 * (1 + 0.01 * np.sin(index / period))
    open_ = np.r_[close[0] * 0.999, close[:-1]]
    high = np.maximum(open_, close) * 1.015
    low = np.minimum(open_, close) * 0.985
    volume = np.full(sessions, 2_000_000.0)

    anchor = close[-4]
    close[-3] = anchor * 1.06
    open_[-3] = anchor * 0.995
    high[-3] = max(open_[-3], close[-3]) * 1.002
    low[-3] = min(open_[-3], close[-3]) * 0.998
    close[-2] = close[-3] * second_gain
    open_[-2] = close[-3]
    high[-2] = max(open_[-2], close[-2]) * 1.002
    low[-2] = min(open_[-2], close[-2]) * 0.998
    close[-1] = close[-2] * third_gain
    open_[-1] = close[-2]
    high[-1] = max(open_[-1], close[-1]) * 1.002
    low[-1] = min(open_[-1], close[-1]) * 0.998
    volume[-2:] = 3_000_000.0

    return pd.DataFrame(
        {
            "Open": open_,
            "High": high,
            "Low": low,
            "Close": close,
            "Volume": volume,
        }
    )


def test_tightened_strategy_filters_weak_underlying_ema_momentum():
    baseline = _load(BASELINE_PATH)
    tightened = _load(TIGHTENED_PATH)
    weak_trend = _continuation_frame(period=4, second_gain=1.02, third_gain=1.005)
    strong_trend = _continuation_frame(period=5, second_gain=1.08, third_gain=1.03)

    assert baseline.matches_entry(weak_trend)
    assert not tightened.matches_entry(weak_trend)
    assert baseline.matches_entry(strong_trend)
    assert tightened.matches_entry(strong_trend)


def test_tightened_strategy_is_causal_and_entry_only():
    strategy = _load(TIGHTENED_PATH)
    frame = _continuation_frame(period=5, second_gain=1.08, third_gain=1.03)
    endpoint = len(frame) - 1
    changed_future = pd.concat([frame, frame.iloc[[-1]] * 100], ignore_index=True)

    assert strategy.matches_entry(frame, endpoint=endpoint)
    assert strategy.matches_entry(changed_future, endpoint=endpoint)
    assert strategy.strategy.exit_struct == ()
