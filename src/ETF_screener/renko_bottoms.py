"""Close-based percentage Renko double and triple bottom detection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import exp, log

import pandas as pd


@dataclass(frozen=True)
class Brick:
    bar: int
    date: str
    level: int
    close: float
    direction: int


def build_bricks(prices: pd.DataFrame, brick_pct: float = 2.0) -> list[Brick]:
    """Build fixed log-percentage bricks from daily closes, with two-brick reversals.

    Intraday highs/lows are deliberately unused because their order is unknown.
    Multiple bricks on one date are possible. The final daily close is assumed final.
    """
    if not 0 < brick_pct < 100:
        raise ValueError("brick_pct must be between 0 and 100")
    frame = prices[["Date", "Close"]].copy()
    frame["Date"] = pd.to_datetime(frame["Date"], errors="coerce")
    frame["Close"] = pd.to_numeric(frame["Close"], errors="coerce")
    frame = frame.dropna().loc[lambda f: f["Close"] > 0]
    frame = frame.sort_values("Date").drop_duplicates("Date", keep="last")
    if frame.empty:
        return []
    base = float(frame.iloc[0]["Close"])
    step = log(1 + brick_pct / 100)
    level = 0
    direction = 0
    bricks: list[Brick] = []
    for bar, row in enumerate(frame.itertuples(index=False)):
        # Truncation toward zero keeps the first brick from appearing on a
        # fractional downward move from the initial anchor.
        position = log(float(row.Close) / base) / step
        target = int(position + (1e-9 if position >= 0 else -1e-9))
        date = row.Date.date().isoformat()
        if target > level and (direction >= 0 or target >= level + 2):
            for next_level in range(level + 1, target + 1):
                bricks.append(Brick(bar, date, next_level, base * exp(next_level * step), 1))
            level, direction = target, 1
        elif target < level and (direction <= 0 or target <= level - 2):
            for next_level in range(level - 1, target - 1, -1):
                bricks.append(Brick(bar, date, next_level, base * exp(next_level * step), -1))
            level, direction = target, -1
    return bricks


def find_bottom(
    bricks: list[Brick],
    *,
    min_bounce: int = 2,
    tolerance: int = 1,
    max_pattern_bricks: int = 40,
    max_pattern_bars: int = 60,
    recent_bars: int = 5,
    max_bricks_since_bottom: int = 4,
    max_bottom_age_days: int = 10,
    min_up_bricks: int = 3,
    last_bar: int | None = None,
    as_of_date: date | None = None,
    breakout: bool = False,
) -> dict | None:
    """Return the latest confirmed bottom, preferring a triple to a double."""
    if (min_bounce < 1 or tolerance < 0 or max_pattern_bricks < 3
            or max_pattern_bars < 1 or recent_bars < 0 or max_bricks_since_bottom < 1
            or max_bottom_age_days < 0 or min_up_bricks < 1
            or min_up_bricks > max_bricks_since_bottom):
        raise ValueError("Invalid pattern limits")
    if len(bricks) < 4:
        return None
    if last_bar is None:
        last_bar = bricks[-1].bar
    if as_of_date is None:
        as_of_date = date.fromisoformat(bricks[-1].date)
    lows = [i for i in range(len(bricks) - 1) if bricks[i].direction == -1 and bricks[i + 1].direction == 1]
    for end in range(len(lows) - 1, 0, -1):
        latest = lows[end]
        if last_bar - bricks[latest].bar > recent_bars:
            break
        age_days = (as_of_date - date.fromisoformat(bricks[latest].date)).days
        if age_days > max_bottom_age_days:
            break
        rising = bricks[latest + 1 :]
        if (len(rising) < min_up_bricks or len(rising) > max_bricks_since_bottom
                or any(brick.direction != 1 for brick in rising)):
            continue
        for count in (3, 2):
            if end + 1 < count:
                continue
            indices = lows[end + 1 - count : end + 1]
            levels = [bricks[i].level for i in indices]
            if max(levels) - min(levels) > tolerance:
                continue
            if indices[-1] - indices[0] > max_pattern_bricks:
                continue
            if bricks[indices[-1]].bar - bricks[indices[0]].bar > max_pattern_bars:
                continue
            peaks = []
            for left, right in zip(indices, indices[1:]):
                peak = max(bricks[i].level for i in range(left + 1, right))
                if peak - max(bricks[left].level, bricks[right].level) < min_bounce:
                    break
                peaks.append(peak)
            if len(peaks) != count - 1:
                continue
            if any(brick.level < min(levels) - tolerance for brick in bricks[latest + 1 :]):
                continue
            neckline = max(peaks)
            if breakout and bricks[-1].level <= neckline:
                continue
            return {
                "pattern": "triple" if count == 3 else "double",
                "bottom_dates": ",".join(bricks[i].date for i in indices),
                "latest_bottom_date": bricks[latest].date,
                "bottom_price": round(bricks[latest].close, 4),
                "neckline_price": round(bricks[0].close * (bricks[1].close / bricks[0].close) ** ((neckline - bricks[0].level) / (bricks[1].level - bricks[0].level)), 4),
                "bricks_since_bottom": len(bricks) - 1 - latest,
                "up_bricks": len(rising),
                "bars_since_bottom": last_bar - bricks[latest].bar,
                "bottom_age_days": age_days,
                "stage": "breakout" if bricks[-1].level > neckline else "rebound",
            }
    return None
