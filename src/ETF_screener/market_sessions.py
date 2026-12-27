"""Exchange calendars for the daily price refresh and screener."""

import json
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _closed_dates() -> dict[str, frozenset[date]]:
    config = Path(__file__).resolve().parents[2] / "config" / "market-closed-dates.json"
    calendars = json.loads(config.read_text(encoding="utf-8"))
    return {
        market: frozenset(date.fromisoformat(day) for day in calendar["dates"])
        for market, calendar in calendars.items()
    }


def session_on_or_before(market: str, day: date) -> date:
    closed_dates = _closed_dates()[market]
    while day.weekday() >= 5 or day in closed_dates:
        day -= timedelta(days=1)
    return day
