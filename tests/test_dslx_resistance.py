from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ETF_screener.dslx import (
    CandleSeries,
    DSLXInterpreter,
    DSLXSyntaxError,
    LevelDefinition,
    parse_program,
    tokenize,
)
from scripts.compare_compression_headroom import classify_headroom

ROOT = Path(__file__).parents[1]
BASE_PATH = ROOT / "strategies" / "dslx" / "ha_compression_breakout.dslx"
HEADROOM_PATH = ROOT / "strategies" / "dslx" / "ha_compression_breakout_headroom.dslx"
BASE_SHA256 = "f94c36bdefa22fb6900ec7e020fc3dce8f264eda27534c27bd30ba6b2c006745"


def _frame(sessions: int = 320) -> pd.DataFrame:
    close = 100.0 + np.arange(sessions) * 0.001
    return pd.DataFrame(
        {
            "Date": pd.bdate_range("2024-01-01", periods=sessions),
            "Open": close - 0.1,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(sessions, 2_000_000.0),
        }
    )


def _high_touch(frame: pd.DataFrame, index: int, price: float = 120.0) -> None:
    frame.loc[index, "High"] = price


def _low_touch(frame: pd.DataFrame, index: int, price: float = 120.0) -> None:
    for row in range(index - 3, index + 4):
        frame.loc[row, ["Open", "Close", "High", "Low"]] = [
            120.4,
            120.5,
            120.8,
            120.2,
        ]
    frame.loc[index, "Low"] = price


def _definition(**overrides: object) -> LevelDefinition:
    values = {
        "name": "overhead_resistance",
        "lookback": 1_260,
        "pivot_span": 3,
        "min_touches": 2,
        "min_separation": 10,
        "zone_width_atr": 0.5,
        "invalidate_closes": 3,
        "invalidation_atr": 0.5,
        **overrides,
    }
    return LevelDefinition(**values)  # type: ignore[arg-type]


def _resistance(frame: pd.DataFrame, endpoint: int | None = None):
    series = CandleSeries(frame)
    resolved = len(frame) - 1 if endpoint is None else endpoint
    return series.resistance(resolved, _definition())


def test_level_and_observation_syntax_is_safe_and_exported() -> None:
    source = HEADROOM_PATH.read_text(encoding="utf-8")
    strategy = DSLXInterpreter.from_program(source)
    fields = {
        column
        for column, _label, _member, _expression in strategy.entry_observation_fields()
    }

    assert strategy.strategy.level_definitions == (_definition(),)
    assert {
        "entry_breakout_resistance_exists",
        "entry_breakout_resistance_lower",
        "entry_breakout_resistance_upper",
        "entry_breakout_resistance_touches",
        "entry_breakout_target_blocked",
        "entry_breakout_target_headroom_pct",
    }.issubset(fields)
    assert "overhead_resistance" in source


def test_invalid_level_settings_and_references_are_rejected() -> None:
    source = HEADROOM_PATH.read_text(encoding="utf-8")
    with pytest.raises(DSLXSyntaxError, match="at least two touches"):
        parse_program(source.replace("min_touches 2", "min_touches 1"))
    with pytest.raises(DSLXSyntaxError, match="unknown name 'missing_level'"):
        parse_program(
            source.replace("overhead_resistance.clear_to", "missing_level.clear_to", 1)
        )


def test_two_separated_highs_form_a_blocking_zone_and_buffer_matters() -> None:
    frame = _frame()
    _high_touch(frame, 260)
    _high_touch(frame, 290, 120.2)
    level = _resistance(frame)

    assert level.exists
    assert level.touches == 2
    assert level.blocks(121.0)
    assert not level.clear_to(118.0, 2.0)
    assert level.clear_to(110.0, 2.0)
    assert level.headroom_pct(121.0) < 0


def test_nearby_pivots_are_one_interaction_and_mixed_pivots_can_confirm() -> None:
    too_close = _frame()
    _high_touch(too_close, 280)
    _high_touch(too_close, 285)
    assert not _resistance(too_close).exists

    mixed = _frame()
    _high_touch(mixed, 260)
    _low_touch(mixed, 290)
    level = _resistance(mixed)
    assert level.exists
    assert level.touches >= 2


def test_confirmed_zone_is_invalidated_by_three_decisive_closes() -> None:
    frame = _frame()
    _high_touch(frame, 250)
    _high_touch(frame, 280)
    frame.loc[290:292, ["Open", "High", "Low", "Close"]] = [
        124.5,
        125.5,
        124.0,
        125.0,
    ]

    assert not _resistance(frame).exists


def test_pivot_requires_right_hand_confirmation_and_is_causal() -> None:
    frame = _frame()
    _high_touch(frame, 260)
    _high_touch(frame, 318)
    assert not _resistance(frame).exists

    extended = pd.concat([frame, _frame(3)], ignore_index=True)
    extended.loc[320:, ["Open", "High", "Low", "Close"]] = [
        100.0,
        101.0,
        99.0,
        100.0,
    ]
    assert _resistance(extended).exists

    endpoint = 300
    original = _resistance(extended, endpoint)
    mutated = extended.copy()
    mutated.loc[endpoint + 1 :, ["Open", "High", "Low", "Close"]] *= 10
    changed_future = _resistance(mutated, endpoint)
    assert changed_future == original


def test_short_history_is_not_treated_as_clear_and_no_zone_is_clear() -> None:
    short = _resistance(_frame(100))
    assert not short.history_complete
    with pytest.raises(Exception, match="one year"):
        short.clear_to(113.0, 1.0)

    clear = _resistance(_frame())
    assert clear.history_complete
    assert not clear.exists
    assert clear.clear_to(113.0, 1.0)


def test_original_compression_strategy_is_unchanged() -> None:
    assert hashlib.sha256(BASE_PATH.read_bytes()).hexdigest() == BASE_SHA256


def test_headroom_strategy_only_adds_the_signed_resistance_surface() -> None:
    baseline = BASE_PATH.read_text(encoding="utf-8")
    candidate = HEADROOM_PATH.read_text(encoding="utf-8")
    level = """  level overhead_resistance {
    lookback 1_260
    pivot_span 3
    min_touches 2
    min_separation 10
    zone_width_atr 0.5
    invalidate_closes 3
    invalidation_atr 0.5
  }

"""
    observe = """
    observe {
      resistance_exists: overhead_resistance.exists
      resistance_lower: overhead_resistance.lower
      resistance_upper: overhead_resistance.upper
      resistance_touches: overhead_resistance.touches
      resistance_age_sessions: overhead_resistance.age_sessions
      resistance_history_sessions: overhead_resistance.history_sessions
      resistance_history_complete: overhead_resistance.history_complete
      target_blocked: overhead_resistance.blocks(close * 1.13)
      target_clear_with_buffer: overhead_resistance.clear_to(close * 1.13, atr(14) * 0.5)
      target_headroom_pct: overhead_resistance.headroom_pct(close * 1.13)
    }
"""
    candidate = candidate.replace(level, "", 1).replace(observe, "", 1)
    candidate = candidate.replace(
        "      && overhead_resistance.clear_to(close * 1.13, atr(14) * 0.5)\n",
        "",
        1,
    ).replace("ha_compression_breakout_headroom", "ha_compression_breakout")

    baseline_tokens = [(token.kind, token.value) for token in tokenize(baseline)]
    candidate_tokens = [(token.kind, token.value) for token in tokenize(candidate)]
    assert candidate_tokens == baseline_tokens


def test_resistance_observations_are_classified_before_filtering() -> None:
    prefix = "entry_breakout_"
    frame = pd.DataFrame(
        [
            {
                prefix + "resistance_history_complete": False,
                prefix + "resistance_exists": False,
            },
            {
                prefix + "resistance_history_complete": True,
                prefix + "resistance_exists": False,
            },
            {
                prefix + "resistance_history_complete": True,
                prefix + "resistance_exists": True,
                prefix + "target_blocked": True,
            },
            {
                prefix + "resistance_history_complete": True,
                prefix + "resistance_exists": True,
                prefix + "target_blocked": False,
                prefix + "target_clear_with_buffer": False,
            },
            {
                prefix + "resistance_history_complete": True,
                prefix + "resistance_exists": True,
                prefix + "target_blocked": False,
                prefix + "target_clear_with_buffer": True,
            },
        ]
    )

    assert classify_headroom(frame)["resistance_class"].tolist() == [
        "insufficient_history",
        "no_resistance",
        "blocked",
        "target_collision",
        "clear",
    ]
