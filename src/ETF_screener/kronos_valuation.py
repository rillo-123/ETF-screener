"""A conservative, repeatable valuation screen for Kronos candidates.

These labels use current Yahoo fundamentals. They are screening signals, not
intrinsic-value estimates; missing or unsuitable data stays unclassified.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timezone

import pandas as pd


def _number(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def assess_valuation(info: Mapping[str, object]) -> str:
    """Classify a quote using cash flow, leverage, and earnings multiples."""
    market_cap = _number(info.get("marketCap"))
    enterprise_value = _number(info.get("enterpriseValue"))
    ebitda = _number(info.get("ebitda"))
    debt = _number(info.get("totalDebt"))
    free_cash_flow = _number(info.get("freeCashflow"))
    revenue = _number(info.get("totalRevenue"))
    forward_pe = _number(info.get("forwardPE"))
    industry = str(info.get("industry") or "").lower()

    if ("biotech" in industry or "drug" in industry) and (revenue or 0) < 1_000_000:
        return "Uncertain"
    if "asset management" in industry:
        if forward_pe is None or forward_pe <= 0:
            return "Uncertain"
        if forward_pe < 10:
            return "Potentially undervalued"
        if forward_pe <= 20:
            return "Fairly valued"
        if forward_pe >= 25:
            return "Potentially overvalued"
        return "Uncertain"

    ev_ebitda = (
        enterprise_value / ebitda
        if enterprise_value is not None and ebitda is not None and ebitda > 0
        else None
    )
    debt_ebitda = debt / ebitda if debt is not None and ebitda is not None and ebitda > 0 else None
    price_fcf = (
        market_cap / free_cash_flow
        if market_cap is not None and free_cash_flow is not None and free_cash_flow > 0
        else None
    )
    if ev_ebitda is None or debt_ebitda is None:
        return "Uncertain"
    if debt_ebitda >= 8:
        return "Uncertain"  # Conglomerate debt needs a sum-of-parts review.
    if debt_ebitda >= 4 and free_cash_flow is not None and free_cash_flow <= 0 and ev_ebitda >= 10:
        return "Potentially overvalued"
    if ev_ebitda >= 22 and (price_fcf is None or price_fcf >= 30):
        return "Potentially overvalued"
    if price_fcf is not None and price_fcf <= 12 and debt_ebitda <= 2:
        return "Potentially undervalued"
    if 8 <= ev_ebitda <= 18 and debt_ebitda <= 3 and (
        (forward_pe is not None and 0 < forward_pe <= 25)
        or (price_fcf is not None and price_fcf <= 35)
    ):
        return "Fairly valued"
    return "Uncertain"


def fetch_valuation_info(ticker: str) -> Mapping[str, object]:
    import yfinance as yf

    outcome: dict[str, object] = {}

    def request() -> None:
        try:
            outcome["info"] = yf.Ticker(ticker).info or {}
        except Exception as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=request, daemon=True)
    worker.start()
    worker.join(20)
    if worker.is_alive():
        raise TimeoutError(f"{ticker} fundamentals lookup exceeded 20 seconds")
    error = outcome.get("error")
    if isinstance(error, Exception):
        raise error
    info = outcome.get("info")
    return info if isinstance(info, Mapping) else {}


def enrich_score(
    frame: pd.DataFrame,
    *,
    info_provider=fetch_valuation_info,
    top_n: int = 10,
) -> tuple[pd.DataFrame, dict]:
    """Assess only the highest raw scores, keeping all other rows empty."""
    frame = frame.copy()
    insert_at = frame.columns.get_loc("signal_date") + 1
    frame.insert(insert_at, "valuation_assessment", "")
    snapshot = {
        "as_of_utc": datetime.now(timezone.utc).isoformat(),
        "source": "Yahoo Finance ticker info",
        "method": "Conservative multiples, cash flow, and leverage screen; not intrinsic value",
        "tickers": {},
    }
    if frame.empty:
        return frame, snapshot
    scores = pd.to_numeric(frame["raw_score"], errors="coerce")
    selected = scores.nlargest(top_n).index
    for position, index in enumerate(selected):
        if position and info_provider is fetch_valuation_info:
            time.sleep(1)
        ticker = str(frame.at[index, "ticker"])
        try:
            info = info_provider(ticker)
            label = assess_valuation(info)
            snapshot["tickers"][ticker] = {
                "assessment": label,
                "metrics": {
                    key: info.get(key) for key in (
                        "industry", "marketCap", "enterpriseValue", "ebitda",
                        "totalDebt", "freeCashflow", "totalRevenue", "forwardPE",
                    )
                },
            }
        except Exception as exc:
            label = "Unavailable"
            snapshot["tickers"][ticker] = {
                "assessment": label, "error": f"{type(exc).__name__}: {exc}"
            }
        frame.at[index, "valuation_assessment"] = label
        print(f"Valuation {len(snapshot['tickers'])}/{len(selected)}: {ticker} · {label}", flush=True)
    return frame, snapshot
