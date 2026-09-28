"""Frozen single-candle EMA-state variants for Issue-021 research."""

from __future__ import annotations

from collections.abc import Mapping

CONTROL_EXPRESSION = 'ema("low", 20,"high", 20).body_within'

COMPRESSION_STATE_EXPRESSIONS: Mapping[str, str] = {
    "candle_under": 'ema("low", 20).candle_under',
    "upper_wick_intersects": 'ema("low", 20).upper_wick_intersects',
    "body_intersects": 'ema("low", 20).body_intersects',
    "body_within_control": CONTROL_EXPRESSION,
}


def build_variant_source(baseline_source: str, state: str) -> str:
    """Change only the signed compression expression and comparison name."""
    try:
        expression = COMPRESSION_STATE_EXPRESSIONS[state]
    except KeyError as exc:
        raise KeyError(f"Unknown compression state: {state}") from exc
    if baseline_source.count(CONTROL_EXPRESSION) != 1:
        raise ValueError("Baseline must contain the control expression exactly once")
    if state == "body_within_control":
        return baseline_source
    baseline_name = "ha_compression_breakout"
    variant_name = f"ha_compression_breakout_{state}"
    if baseline_source.count(baseline_name) != 2:
        raise ValueError("Baseline strategy/run name must occur exactly twice")
    return baseline_source.replace(CONTROL_EXPRESSION, expression, 1).replace(
        baseline_name, variant_name
    )


def restore_variant_to_control(variant_source: str, state: str) -> str:
    """Normalize a generated variant for an exact structural comparison."""
    if state == "body_within_control":
        return variant_source
    expression = COMPRESSION_STATE_EXPRESSIONS[state]
    variant_name = f"ha_compression_breakout_{state}"
    if variant_source.count(expression) != 1 or variant_source.count(variant_name) != 2:
        raise ValueError("Variant does not contain the expected signed substitutions")
    return variant_source.replace(expression, CONTROL_EXPRESSION, 1).replace(
        variant_name, "ha_compression_breakout"
    )
