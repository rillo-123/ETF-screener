"""Scale-independent change in percent per observation interval."""

from dataclasses import dataclass
import math
from collections.abc import Iterable


@dataclass(frozen=True)
class RegressionTrend:
    """Causal log-linear trend measured across a trailing value window."""

    slope_pct: float
    r_squared: float


def normalized_slope(current: float, previous: float, window: int) -> float:
    """Return 100 * (current / previous - 1) / window, or NaN if undefined.

    The caller supplies observations exactly ``window`` candles apart. This is
    arithmetic relative change per candle, not a compounded or regression rate.
    """
    if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
        raise ValueError("Slope window must be a positive integer")
    if not math.isfinite(current) or not math.isfinite(previous) or previous == 0:
        return math.nan
    result = 100.0 * (current / previous - 1.0) / window
    return result if math.isfinite(result) else math.nan


def log_regression_trend(values: Iterable[float]) -> RegressionTrend:
    """Fit log(value) against session index and return slope percent plus R².

    The supplied observations must be chronological, finite, positive, and
    contain at least two values. Invalid inputs return NaN measurements so each
    caller can apply its own unavailable-value behavior.
    """
    raw = [float(value) for value in values]
    if len(raw) < 2 or any(not math.isfinite(value) or value <= 0 for value in raw):
        return RegressionTrend(math.nan, math.nan)

    logged = [math.log(value) for value in raw]
    count = len(logged)
    mean_x = (count - 1) / 2.0
    mean_y = sum(logged) / count
    denominator = sum((index - mean_x) ** 2 for index in range(count))
    if denominator == 0:
        return RegressionTrend(math.nan, math.nan)
    beta = (
        sum((index - mean_x) * (value - mean_y) for index, value in enumerate(logged))
        / denominator
    )
    slope_pct = math.expm1(beta) * 100.0

    total_variation = sum((value - mean_y) ** 2 for value in logged)
    if total_variation <= 1e-24:
        r_squared = 1.0
    else:
        intercept = mean_y - beta * mean_x
        residual_variation = sum(
            (value - (intercept + beta * index)) ** 2
            for index, value in enumerate(logged)
        )
        r_squared = max(0.0, min(1.0, 1.0 - residual_variation / total_variation))

    if not math.isfinite(slope_pct) or not math.isfinite(r_squared):
        return RegressionTrend(math.nan, math.nan)
    return RegressionTrend(slope_pct, r_squared)
