import math

import pytest

from ETF_screener.slope import log_regression_trend


def test_log_regression_trend_recovers_exponential_growth():
    values = [100.0 * 1.01**index for index in range(21)]

    result = log_regression_trend(values)

    assert result.slope_pct == pytest.approx(1.0)
    assert result.r_squared == pytest.approx(1.0)


def test_log_regression_trend_is_scale_independent_and_defines_flat_fit():
    values = [80.0, 80.5, 81.4, 82.0, 83.1]

    original = log_regression_trend(values)
    scaled = log_regression_trend([value * 100 for value in values])
    flat = log_regression_trend([42.0] * 10)

    assert scaled.slope_pct == pytest.approx(original.slope_pct)
    assert scaled.r_squared == pytest.approx(original.r_squared)
    assert flat.slope_pct == pytest.approx(0.0)
    assert flat.r_squared == pytest.approx(1.0)


@pytest.mark.parametrize("values", [[], [100], [100, 0], [100, math.inf]])
def test_log_regression_trend_returns_unavailable_for_invalid_input(values):
    result = log_regression_trend(values)

    assert math.isnan(result.slope_pct)
    assert math.isnan(result.r_squared)
