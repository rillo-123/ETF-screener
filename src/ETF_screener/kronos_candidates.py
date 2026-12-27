"""Choose a liquid, recent local universe for exploratory Kronos scoring."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from functools import lru_cache
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from ETF_screener.config_loader import sqlite_price_database
from ETF_screener.database import read_kronos_history, read_ohlcv

CATALOGUES = {
    "nasdaq": "nasdaq.json",
    "sweden": "sweden.json",
    "xetra": "xetra.json",
}
EXCLUDED_SECURITY = re.compile(r"\b(rights?|warrants?|units?|preferred)\b", re.I)
TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,14}$")


@lru_cache(maxsize=6)
def _catalogue_for(path: Path, modified_ns: int) -> dict:
    return json.loads(
        path.read_text(encoding="utf-8")
    )


def _eligible_catalogue_entry(market: str, item: dict) -> bool:
    if str(item.get("status", "active")).lower() != "active":
        return False
    if market == "nasdaq":
        if item.get("is_etf") or item.get("asset_class") != "SHARES":
            return False
        if EXCLUDED_SECURITY.search(str(item.get("security_name", ""))):
            return False
    return True


def candidate_metrics(
    frame: pd.DataFrame,
    *,
    lookback: int,
    min_turnover: float,
    min_price: float,
    min_volume_ratio: float,
    max_drawdown_pct: float,
    min_20d_return_pct: float,
    max_20d_return_pct: float | None = None,
    min_range_pct: float,
    max_price: float | None = None,
    recent_gain_days: int | None = None,
    min_recent_gain_pct: float | None = None,
    rejections: Counter[str] | None = None,
) -> tuple[dict | None, bool]:
    """Evaluate one dated snapshot with the same gate used for live candidates."""
    def reject(reason: str, discontinuous: bool = False) -> tuple[None, bool]:
        if rejections is not None:
            rejections[reason] += 1
        return None, discontinuous

    if len(frame) < max(lookback, 61, (recent_gain_days or 0) + 1):
        return reject("short_history")
    context_close = frame.Close.tail(lookback).to_numpy(dtype=float)
    if np.any(context_close <= 0) or not np.all(np.isfinite(context_close)):
        return reject("invalid_context_close")
    close_ratio = context_close[1:] / context_close[:-1]
    if np.any((close_ratio >= 5) | (close_ratio <= 0.2)):
        return reject("discontinuous_history", True)
    context = frame.tail(lookback)
    context_open = context.Open.to_numpy(dtype=float)
    context_high = context.High.to_numpy(dtype=float)
    if (
        not np.all(np.isfinite(context_open))
        or not np.all(np.isfinite(context_high))
        or np.any(context_open <= 0)
        or np.any(context_high >= 5 * np.maximum(context_open, context_close))
    ):
        return reject("discontinuous_history", True)
    recent = frame.tail(61)
    close = recent.Close.to_numpy(dtype=float)
    high = recent.High.to_numpy(dtype=float)
    low = recent.Low.to_numpy(dtype=float)
    volume = recent.Volume.fillna(0).to_numpy(dtype=float)
    if np.any(close <= 0) or not np.all(np.isfinite(close)) or close[-1] < min_price:
        return reject("min_price_or_invalid_close")
    if max_price is not None and close[-1] > max_price:
        return reject("max_price")
    recent_gain_pct = None
    if recent_gain_days is not None and min_recent_gain_pct is not None:
        prior_close = float(frame.Close.iloc[-recent_gain_days - 1])
        if not np.isfinite(prior_close) or prior_close <= 0:
            return reject("invalid_recent_gain_baseline")
        recent_gain_pct = float((close[-1] / prior_close - 1) * 100)
        if recent_gain_pct < min_recent_gain_pct:
            return reject("min_recent_gain_pct")
    turnover = float(np.median(close[-20:] * volume[-20:]))
    if not np.isfinite(turnover) or turnover < min_turnover:
        return reject("min_turnover")
    baseline_volume = float(np.median(volume[-60:-5]))
    recent_volume = float(np.median(volume[-5:]))
    if baseline_volume <= 0 or not np.isfinite(baseline_volume):
        return reject("invalid_baseline_volume")
    volume_ratio = recent_volume / baseline_volume
    if not np.isfinite(volume_ratio) or volume_ratio < min_volume_ratio:
        return reject("min_volume_ratio")
    recent_close = close[-20:]
    peak = np.maximum.accumulate(recent_close)
    drawdown_pct = float(np.max((peak - recent_close) / peak) * 100)
    if drawdown_pct > max_drawdown_pct:
        return reject("max_drawdown_pct")
    return_20d_pct = float((close[-1] / close[-21] - 1) * 100)
    if return_20d_pct <= min_20d_return_pct:
        return reject("min_20d_return_pct")
    if max_20d_return_pct is not None and return_20d_pct > max_20d_return_pct:
        return reject("max_20d_return_pct")
    return_50d_pct = float((close[-1] / close[-51] - 1) * 100)
    sma20 = float(np.mean(recent_close))
    sma50 = float(np.mean(close[-50:]))
    prior_sma50 = float(np.mean(close[-60:-10]))
    if (
        close[-1] <= sma20
        or return_50d_pct <= 0
        or sma20 <= sma50
        or sma50 <= prior_sma50
    ):
        return reject("trend_checks")
    true_range = np.maximum.reduce(
        [
            high[1:] - low[1:],
            np.abs(high[1:] - close[:-1]),
            np.abs(low[1:] - close[:-1]),
        ]
    )
    atr_pct = float(np.median(true_range[-20:] / close[-20:]) * 100)
    if not np.isfinite(atr_pct) or atr_pct < min_range_pct:
        return reject("min_range_pct")
    metrics = {
        "latest_date": str(pd.Timestamp(frame.Date.iloc[-1]).date()),
        "atr_pct": round(atr_pct, 4),
        "median_turnover": round(turnover, 2),
        "volume_ratio": round(volume_ratio, 4),
        "drawdown_pct": round(drawdown_pct, 4),
        "return_20d_pct": round(return_20d_pct, 4),
        "return_50d_pct": round(return_50d_pct, 4),
    }
    if recent_gain_pct is not None:
        metrics["recent_gain_pct"] = round(recent_gain_pct, 4)
    return metrics, False


def eligible_refreshed_ticker(
    market: str,
    ticker: str,
    session: str,
    price_db: Path,
    config_dir: Path,
    options: dict,
    *,
    parquet: Path | None = None,
) -> dict | None:
    """Apply the live candidate gate to one ticker at the exact session date."""
    if market not in CATALOGUES or not TICKER_RE.fullmatch(ticker):
        return None
    catalogue_path = (config_dir / CATALOGUES[market]).resolve()
    catalogue = _catalogue_for(catalogue_path, catalogue_path.stat().st_mtime_ns)
    item = catalogue.get(ticker)
    if not isinstance(item, dict) or not _eligible_catalogue_entry(market, item):
        return None
    frame = read_kronos_history(
        price_db, ticker, session, parquet,
        max(61, int(options["lookback"]), int(options.get("recent_gain_days") or 0) + 1),
    )
    metrics, _ = candidate_metrics(
        frame,
        lookback=int(options["lookback"]),
        min_turnover=float(options["min_turnover"]),
        min_price=float(options["min_price"]),
        max_price=(
            float(options["max_price"])
            if options.get("max_price") is not None else None
        ),
        recent_gain_days=(
            int(options["recent_gain_days"])
            if options.get("recent_gain_days") is not None else None
        ),
        min_recent_gain_pct=(
            float(options["min_recent_gain_pct"])
            if options.get("min_recent_gain_pct") is not None else None
        ),
        min_volume_ratio=float(options["min_volume_ratio"]),
        max_drawdown_pct=float(options["max_drawdown_pct"]),
        min_20d_return_pct=float(options["min_20d_return_pct"]),
        max_20d_return_pct=(
            float(options["max_20d_return_pct"])
            if options.get("max_20d_return_pct") is not None else None
        ),
        min_range_pct=float(options["min_range_pct"]),
    )
    return metrics if metrics is not None and metrics["latest_date"] == session else None


def scan_candidates(
    market: str,
    prices: Path,
    config_dir: Path,
    *,
    lookback: int,
    max_stocks: int,
    min_turnover: float,
    min_price: float,
    min_volume_ratio: float = 1.0,
    max_drawdown_pct: float = 25.0,
    min_20d_return_pct: float = 0.0,
    max_20d_return_pct: float | None = None,
    min_range_pct: float = 2.0,
    max_price: float | None = None,
    recent_gain_days: int | None = None,
    min_recent_gain_pct: float | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[list[dict], dict]:
    """Select active, liquid histories within a recent drawdown limit.

    This prefilter makes a bounded model run practical. It is a candidate
    selection rule, not a probability estimate or a trading signal.
    """
    if market not in CATALOGUES:
        raise ValueError(f"Unknown market: {market}")
    if (recent_gain_days is None) != (min_recent_gain_pct is None):
        raise ValueError("recent_gain_days and min_recent_gain_pct must be set together")
    if recent_gain_days is not None and recent_gain_days < 1:
        raise ValueError("recent_gain_days must be positive")
    catalogue = json.loads(
        (config_dir / CATALOGUES[market]).read_text(encoding="utf-8")
    )
    candidates = []
    local_count = 0
    discontinuous_count = 0
    rejections: Counter[str] = Counter()
    total = len(catalogue)
    database = sqlite_price_database(prices)
    for completed, (ticker, item) in enumerate(catalogue.items()):
        if on_progress is not None and completed % 25 == 0:
            on_progress(completed, total)
        symbol = str(ticker).upper()
        if not TICKER_RE.fullmatch(symbol) or not _eligible_catalogue_entry(
            market, item
        ):
            rejections["catalogue_excluded"] += 1
            continue
        path = prices / f"{symbol.lower()}_data.parquet"
        if database is None and not path.is_file():
            rejections["missing_history"] += 1
            continue
        try:
            frame = (read_ohlcv(database, symbol) if database is not None else pd.read_parquet(
                path, columns=["Date", "Open", "High", "Low", "Close", "Volume"],
            ))
            if frame.empty and database is not None:
                rejections["missing_history"] += 1
                continue
            local_count += 1
            frame = frame.dropna(subset=["Date", "Open", "High", "Low", "Close"])
            frame = frame.sort_values("Date").drop_duplicates("Date", keep="last")
            metrics, discontinuous = candidate_metrics(
                frame,
                lookback=lookback,
                min_turnover=min_turnover,
                min_price=min_price,
                max_price=max_price,
                recent_gain_days=recent_gain_days,
                min_recent_gain_pct=min_recent_gain_pct,
                min_volume_ratio=min_volume_ratio,
                max_drawdown_pct=max_drawdown_pct,
                min_20d_return_pct=min_20d_return_pct,
                max_20d_return_pct=max_20d_return_pct,
                min_range_pct=min_range_pct,
                rejections=rejections,
            )
            discontinuous_count += discontinuous
            if metrics is None:
                continue
            candidates.append({"ticker": symbol, **metrics})
        except (OSError, ValueError, KeyError, TypeError):
            rejections["read_error"] += 1
            continue
    if on_progress is not None:
        on_progress(total, total)
    if not candidates:
        raise ValueError(
            f"No local {market} histories passed the data and liquidity checks"
        )
    newest = max(row["latest_date"] for row in candidates)
    recent_cutoff = str((pd.Timestamp(newest) - pd.Timedelta(days=7)).date())
    fresh = [row for row in candidates if row["latest_date"] >= recent_cutoff]
    rejections["stale_history"] = len(candidates) - len(fresh)
    fresh.sort(
        key=lambda row: (-row["volume_ratio"], -row["median_turnover"], row["ticker"])
    )
    selected = fresh[:max_stocks]
    return selected, {
        "market": market,
        "catalogue_count": len(catalogue),
        "local_histories": local_count,
        "eligible_count": len(fresh),
        "skipped_discontinuous_histories": discontinuous_count,
        "selected_count": len(selected),
        "rejection_counts": dict(rejections),
        "newest_market_date": newest,
        "selection": f"Highest recent volume relative to baseline among liquid, fresh histories with at least {lookback} bars, 20-session return above {min_20d_return_pct}%{f' and at most {max_20d_return_pct}%' if max_20d_return_pct is not None else ''}{f', gain of at least {min_recent_gain_pct}% over {recent_gain_days} sessions' if recent_gain_days is not None else ''}, positive 50-session return, rising 50-session average, close above its 20-session average, median daily range at least {min_range_pct}%, and drawdown at or below {max_drawdown_pct}%",
        "min_turnover": min_turnover,
        "min_price": min_price,
        "max_price": max_price,
        "recent_gain_days": recent_gain_days,
        "min_recent_gain_pct": min_recent_gain_pct,
        "min_volume_ratio": min_volume_ratio,
        "max_drawdown_pct": max_drawdown_pct,
        "min_20d_return_pct": min_20d_return_pct,
        "max_20d_return_pct": max_20d_return_pct,
        "min_range_pct": min_range_pct,
    }
