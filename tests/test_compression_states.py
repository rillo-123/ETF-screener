from pathlib import Path

import pandas as pd

from ETF_screener.compression_states import (
    COMPRESSION_STATE_EXPRESSIONS,
    build_variant_source,
    restore_variant_to_control,
)
from ETF_screener.dslx import CandleSeries, EMABand, IndicatorValue
from scripts.compare_compression_states import (
    _outcome_summary,
    _result_table,
    _traversal_summary,
)

ROOT = Path(__file__).parents[1]
BASELINE = ROOT / "strategies" / "dslx" / "ha_compression_breakout.dslx"


def _candle(*, open_: float, high: float, low: float, close: float):
    frame = pd.DataFrame(
        {
            "open": [open_],
            "high": [high],
            "low": [low],
            "close": [close],
            "volume": [1_000.0],
        }
    )
    return CandleSeries(frame).last


def test_active_compression_strategy_uses_ema50_for_trend_regime():
    source = BASELINE.read_text(encoding="utf-8")

    assert 'slope(ema("close", 50), 20) > 0' in source
    assert 'trend(ema("close", 50), 40).r_squared >= 0.80' in source
    assert 'trend(ema("close", 20), 20)' not in source


def test_single_line_geometry_distinguishes_below_wick_and_body_states():
    below = _candle(open_=8.0, high=9.5, low=7.5, close=9.0)
    wick = _candle(open_=8.0, high=10.0, low=7.5, close=9.0)
    body = _candle(open_=9.0, high=11.5, low=8.5, close=11.0)

    assert IndicatorValue(10.0, 0.0, below).candle_under
    assert not IndicatorValue(10.0, 0.0, below).upper_wick_intersects
    assert IndicatorValue(10.0, 0.0, wick).upper_wick_intersects
    assert not IndicatorValue(10.0, 0.0, wick).body_intersects
    assert IndicatorValue(10.0, 0.0, body).body_intersects
    assert not IndicatorValue(10.0, 0.0, body).upper_wick_intersects


def test_body_within_channel_is_a_distinct_inclusive_state():
    frame = pd.DataFrame(
        {
            "open": [9.5] * 20,
            "high": [11.0] * 20,
            "low": [9.0] * 20,
            "close": [10.5] * 20,
            "volume": [1_000.0] * 20,
        }
    )
    candle = CandleSeries(frame).last

    assert EMABand(candle, "low", 20, "high", 20).body_within


def test_generated_variants_change_only_signed_expression_and_name():
    baseline = BASELINE.read_text(encoding="utf-8")

    for state, expression in COMPRESSION_STATE_EXPRESSIONS.items():
        generated = build_variant_source(baseline, state)
        assert generated.count(expression) == 1
        assert restore_variant_to_control(generated, state) == baseline


def test_unknown_variant_and_modified_baseline_fail_closed():
    baseline = BASELINE.read_text(encoding="utf-8")

    try:
        build_variant_source(baseline, "unknown")
    except KeyError as exc:
        assert "Unknown compression state" in str(exc)
    else:
        raise AssertionError("unknown state should fail")

    try:
        build_variant_source(
            baseline.replace(".body_within", ".candle_within"), "candle_under"
        )
    except ValueError as exc:
        assert "control expression" in str(exc)
    else:
        raise AssertionError("modified baseline should fail")


def test_empty_result_summaries_are_zero_instead_of_failing():
    counters = {
        "successful_windows": 0,
        "failed_windows": 0,
        "unresolved_windows": 0,
    }

    assert _outcome_summary(pd.DataFrame())["resolved_outcomes"] == 0
    assert _traversal_summary(pd.DataFrame(), counters)["resolved_windows"] == 0


def test_report_table_formats_a_missing_hit_rate():
    empty = {
        "resolved_windows": 0,
        "successful_windows": 0,
        "failed_windows": 0,
        "hit_rate_pct": None,
        "wilson_95_pct": None,
        "matching_tickers": 0,
        "median_days_to_target": None,
    }
    results = {
        state: {"normal_traversal": empty} for state in COMPRESSION_STATE_EXPRESSIONS
    }

    assert "| n/a | n/a |" in _result_table(results, "normal_traversal")
