"""Scan local price history for close-based Renko double/triple bottoms."""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sqlite3
import sys
import time

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ETF_screener.config_loader import get_paths, sqlite_price_database  # noqa: E402
from ETF_screener.renko_bottoms import build_bricks, find_bottom  # noqa: E402 - src path is set above

OUTPUT_COLUMNS = (
    "ticker", "data_date", "last_close", "pattern", "bottom_dates",
    "latest_bottom_date", "bottom_price", "neckline_price",
    "up_bricks", "bricks_since_bottom", "bars_since_bottom", "bottom_age_days", "stage",
)


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("parquet", "sqlite"), default="parquet")
    parser.add_argument("--path", type=Path, help="Parquet directory or SQLite database")
    parser.add_argument("--catalog", type=Path, default=ROOT / "config/nasdaq.json", help="Nasdaq symbol catalog")
    parser.add_argument("--tickers", nargs="*", help="Nasdaq symbols to scan; default is the full Nasdaq catalog")
    parser.add_argument("--brick-pct", type=float, default=2.0)
    parser.add_argument("--min-bounce", type=int, default=2, help="Minimum bounce in bricks between lows")
    parser.add_argument("--tolerance", type=int, default=1, help="Maximum low difference in bricks")
    parser.add_argument("--recent-bars", type=int, default=5, help="Maximum daily bars since latest low")
    parser.add_argument("--max-bottom-age-days", type=int, default=10, help="Calendar days from latest low to latest price date")
    parser.add_argument("--min-up-bricks", type=int, default=3, help="Consecutive upward bricks required after latest low")
    parser.add_argument("--max-bricks-since-bottom", type=int, default=4)
    parser.add_argument("--max-pattern-bricks", type=int, default=40)
    parser.add_argument("--max-pattern-bars", type=int, default=60)
    parser.add_argument("--lookback", type=int, default=500, help="Daily bars per symbol")
    parser.add_argument("--max-data-age-days", type=int, default=14)
    parser.add_argument("--breakout", action="store_true", help="Require last brick above the neckline")
    parser.add_argument("--output", type=Path, help="Optional CSV path")
    return parser.parse_args()


def scan_frame(ticker: str, frame: pd.DataFrame, args: argparse.Namespace) -> dict | None:
    columns = {column.lower(): column for column in frame.columns}
    if not {"date", "close"}.issubset(columns):
        return None
    frame = frame.rename(columns={columns["date"]: "Date", columns["close"]: "Close"})
    frame["Date"] = pd.to_datetime(frame["Date"], errors="coerce")
    frame = frame.dropna(subset=["Date", "Close"]).sort_values("Date").tail(args.lookback)
    if frame.empty:
        return None
    latest = frame["Date"].iloc[-1].date()
    if (date.today() - latest).days > args.max_data_age_days:
        return None
    bricks = build_bricks(frame, args.brick_pct)
    match = find_bottom(
        bricks,
        min_bounce=args.min_bounce,
        tolerance=args.tolerance,
        max_pattern_bricks=args.max_pattern_bricks,
        max_pattern_bars=args.max_pattern_bars,
        recent_bars=args.recent_bars,
        max_bricks_since_bottom=args.max_bricks_since_bottom,
        max_bottom_age_days=args.max_bottom_age_days,
        min_up_bricks=args.min_up_bricks,
        last_bar=len(frame.drop_duplicates("Date")) - 1,
        as_of_date=latest,
        breakout=args.breakout,
    )
    if match is None:
        return None
    return {"ticker": ticker, "data_date": latest.isoformat(), "last_close": round(float(frame["Close"].iloc[-1]), 4), **match}


def main() -> None:
    args = arguments()
    if args.lookback < 10 or args.max_data_age_days < 0:
        raise SystemExit("--lookback must be >= 10 and --max-data-age-days >= 0")
    configured = get_paths(validate_storage=args.source == "parquet")
    default = configured["data"]["parquet" if args.source == "parquet" else "etf_db"]
    path = args.path or Path(default)
    if not path.is_absolute():
        path = ROOT / path
    database = sqlite_price_database(path) if args.source == "parquet" else None
    if database is not None:
        path, args.source = database, "sqlite"
    if not path.exists():
        raise SystemExit(f"Price history not found: {path}")
    with args.catalog.open(encoding="utf-8") as handle:
        catalog = json.load(handle)
    nasdaq = {
        str(item.get("yahoo_symbol") or symbol).upper()
        for symbol, item in catalog.items()
        if item.get("status") == "active" and item.get("market") == "NASDAQ"
    }
    wanted = nasdaq & {symbol.upper() for symbol in args.tickers} if args.tickers else nasdaq
    results = []
    scanned = 0
    started = time.monotonic()
    total = len(wanted)
    print(f"Scanning {total} active Nasdaq symbols from {path}...", flush=True)

    def progress(checked: int) -> None:
        if checked % 250 == 0 or checked == total:
            elapsed = time.monotonic() - started
            print(f"Progress: {checked}/{total} ({checked / total:.0%}), {scanned} histories, {len(results)} matches, {elapsed:.0f}s", flush=True)

    if args.source == "parquet":
        for checked, ticker in enumerate(sorted(wanted), 1):
            file = path / f"{ticker.lower()}_data.parquet"
            if not file.is_file():
                progress(checked)
                continue
            scanned += 1
            try:
                frame = pd.read_parquet(file, columns=["Date", "Close"])
                match = scan_frame(ticker, frame, args)
            except (OSError, ValueError, KeyError) as exc:
                print(f"Skipping {ticker}: {exc}")
                progress(checked)
                continue
            if match:
                results.append(match)
            progress(checked)
    else:
        with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as conn:
            for checked, ticker in enumerate(sorted(wanted), 1):
                frame = pd.read_sql_query(
                    "SELECT date, close FROM etf_data WHERE ticker = ? ORDER BY date DESC LIMIT ?",
                    conn, params=(ticker, args.lookback),
                )
                scanned += 1
                match = scan_frame(ticker, frame, args)
                if match:
                    results.append(match)
                progress(checked)
    results.sort(key=lambda row: (row["bars_since_bottom"], row["pattern"] != "triple", row["ticker"]))
    output = pd.DataFrame(results, columns=OUTPUT_COLUMNS)
    print(f"Scanned {scanned} symbols; found {len(output)} bottoms.")
    if not output.empty:
        print(output.to_string(index=False))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        output.to_csv(args.output, index=False)
        print(f"Saved {args.output}")


if __name__ == "__main__":
    main()
