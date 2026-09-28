from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from ETF_screener.dslx import DSLXProgramInterpreter, parse_program

ROOT = Path(__file__).parents[1]
FROZEN_PATH = ROOT / "strategies" / "dslx" / "ha_continuation_15_in_30.dslx"
RECENT_PATH = ROOT / "strategies" / "dslx" / "ha_continuation_15_in_30_recent.dslx"


def _matching_frame() -> pd.DataFrame:
    sessions = 100
    index = np.arange(sessions)
    close = 100 * (1 + 0.01 * np.sin(index / 5))
    open_ = np.r_[close[0] * 0.999, close[:-1]]
    high = np.maximum(open_, close) * 1.025
    low = np.minimum(open_, close) * 0.975
    volume = np.full(sessions, 2_000_000.0)

    anchor = close[-4]
    close[-3] = anchor * 1.06
    open_[-3] = anchor * 0.995
    high[-3] = max(open_[-3], close[-3]) * 1.002
    low[-3] = min(open_[-3], close[-3]) * 0.998
    close[-2] = close[-3] * 1.08
    open_[-2] = close[-3]
    high[-2] = max(open_[-2], close[-2]) * 1.002
    low[-2] = min(open_[-2], close[-2]) * 0.998
    close[-1] = close[-2] * 1.03
    open_[-1] = close[-2]
    high[-1] = max(open_[-1], close[-1]) * 1.002
    low[-1] = min(open_[-1], close[-1]) * 0.998
    volume[-2:] = 3_000_000.0
    return pd.DataFrame(
        {
            "Date": pd.bdate_range("2025-01-01", periods=sessions),
            "Open": open_,
            "High": high,
            "Low": low,
            "Close": close,
            "Volume": volume,
        }
    )


def _append_red_sessions(frame: pd.DataFrame, count: int) -> pd.DataFrame:
    result = frame.copy()
    for _ in range(count):
        previous_close = float(result["Close"].iloc[-1])
        date = pd.Timestamp(result["Date"].iloc[-1]) + pd.offsets.BDay()
        result.loc[len(result)] = {
            "Date": date,
            "Open": previous_close,
            "High": previous_close * 1.002,
            "Low": previous_close * 0.978,
            "Close": previous_close * 0.98,
            "Volume": 2_000_000.0,
        }
    return result


def _matches(frame: pd.DataFrame):
    source = RECENT_PATH.read_text(encoding="utf-8")
    shown = DSLXProgramInterpreter(source).run(
        selected={"TEST": frame},
        universes={"universe.selected": {"TEST": frame}},
    )
    return shown["matches"]


def test_recent_variant_changes_only_name_and_scan_directive() -> None:
    frozen = FROZEN_PATH.read_text(encoding="utf-8")
    expected = frozen.replace(
        "strategy ha_continuation_15_in_30 {",
        "strategy ha_continuation_15_in_30_recent {",
        1,
    ).replace("scan latest", "scan within 2 candles", 1)
    expected = expected.replace(
        "let matches = ha_continuation_15_in_30.run()",
        "let matches = ha_continuation_15_in_30_recent.run()",
        1,
    )

    assert RECENT_PATH.read_text(encoding="utf-8") == expected
    strategy = parse_program(expected).strategies[0]
    assert strategy.scan == "within:2"
    assert strategy.exit_struct == ()


def test_recent_variant_includes_age_zero_and_one_but_not_two() -> None:
    current = _matches(_matching_frame())
    one_session_old = _matches(_append_red_sessions(_matching_frame(), 1))
    two_sessions_old = _matches(_append_red_sessions(_matching_frame(), 2))

    assert [match.age for match in current] == [0]
    assert [match.age for match in one_session_old] == [1]
    assert len(two_sessions_old) == 0
