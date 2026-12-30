"""Prepare or top up the focused Nasdaq price history."""

import argparse
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from ETF_screener.config_loader import get_paths
from ETF_screener.database import MarketDatabase
from ETF_screener.indicators import add_indicators
from ETF_screener.market_data_provider import create_market_data_provider
from ETF_screener.market_data_service import MarketDataRefresher
from ETF_screener.storage import ParquetStorage


def prepare(args: argparse.Namespace) -> None:
    focus = json.loads(Path("config/nasdaq_focus.json").read_text(encoding="utf-8"))
    directory = Path(args.stage_dir or get_paths()["data"]["parquet"])
    directory.mkdir(parents=True, exist_ok=True)
    storage = ParquetStorage(str(directory))
    checkpoint = directory / "nasdaq-history-status.json"
    status = json.loads(checkpoint.read_text()) if checkpoint.exists() else {}
    provider = create_market_data_provider()
    db = None if args.stage_dir else MarketDatabase()
    consecutive_failures = 0
    for index, ticker in enumerate(focus["tickers"], 1):
        previous = status.get(ticker, {})
        if (
            previous.get("status") == "downloaded"
            and not storage.load_etf_data(ticker).empty
        ):
            continue
        try:
            frame = provider.fetch_historical_data(ticker, days=1830)
            if frame.empty:
                raise ValueError("Provider returned no history")
            frame = (
                frame.sort_values("Date").drop_duplicates("Date").reset_index(drop=True)
            )
            if pd.to_datetime(frame["Date"]).max().date().isoformat() < focus["as_of"]:
                raise ValueError(
                    "Provider history is older than the selection snapshot"
                )
            if (
                not frame[["Open", "High", "Low", "Close", "Volume"]]
                .notna()
                .all()
                .all()
            ):
                raise ValueError("Incomplete OHLCV history")
            frame = add_indicators(frame)
            storage.save_etf_data(frame, ticker)
            if db is not None:
                db.insert_dataframe(frame, ticker)
            status[ticker] = {
                "status": "downloaded",
                "rows": len(frame),
                "start": str(frame.Date.min()),
                "end": str(frame.Date.max()),
            }
            consecutive_failures = 0
        except Exception as exc:
            status[ticker] = {"status": "failed", "error": str(exc)}
            consecutive_failures += 1
        temporary = checkpoint.with_suffix(".tmp")
        temporary.write_text(json.dumps(status, indent=2), encoding="utf-8")
        temporary.replace(checkpoint)
        print(f"{index}/{len(focus['tickers'])} {ticker}: {status[ticker]}", flush=True)
        if consecutive_failures >= 5:
            raise RuntimeError(
                "Five consecutive provider failures; progress saved for retry"
            )
    if any(
        status.get(ticker, {}).get("status") != "downloaded"
        for ticker in focus["tickers"]
    ):
        raise RuntimeError("Some symbols failed; rerun to retry only those symbols")


class CompletedSessionProvider:
    def __init__(self, provider, end_date: date):
        self.provider = provider
        self.end_date = end_date
        self.name = provider.name

    def fetch_historical_data(
        self,
        symbol,
        days=365,
        start_date=None,
        end_date=None,
        interval="1d",
        cancel_event=None,
    ):
        return self.provider.fetch_historical_data(
            symbol,
            days=days,
            start_date=start_date,
            end_date=self.end_date,
            interval=interval,
            cancel_event=cancel_event,
        )


def remove_unfinished_rows(db_path: str, tickers: list[str], cutoff: date) -> int:
    """Discard current-session rows for the focused scan universe."""
    with sqlite3.connect(db_path, timeout=30) as connection:
        removed = 0
        for offset in range(0, len(tickers), 400):
            chunk = tickers[offset : offset + 400]
            placeholders = ",".join("?" for _ in chunk)
            cursor = connection.execute(
                f"DELETE FROM etf_data WHERE date >= ? AND ticker IN ({placeholders})",
                [cutoff.isoformat(), *chunk],
            )
            removed += cursor.rowcount
        connection.commit()
    return removed


def top_up(args: argparse.Namespace) -> None:
    paths = get_paths()
    if paths.get("storage_mode") != "local":
        raise SystemExit("This top-up requires storage_mode='local'.")

    focus_path = Path(paths["nasdaq_focus_file"])
    tickers = json.loads(focus_path.read_text(encoding="utf-8"))["tickers"]
    # Yahoo's end date is exclusive. During the trading day, omit today's
    # unfinished candle; after the regular session closes, include it.
    eastern_now = datetime.now(ZoneInfo("America/New_York"))
    cutoff = args.cutoff or eastern_now.date()
    if (
        args.cutoff is None
        and eastern_now.weekday() < 5
        and (eastern_now.hour, eastern_now.minute) >= (16, 15)
    ):
        cutoff = date.fromordinal(cutoff.toordinal() + 1)
    print(
        f"Topping up {len(tickers)} focused Nasdaq tickers through the "
        f"last completed session before {cutoff.isoformat()}",
        flush=True,
    )

    if args.cleanup_only:
        removed = remove_unfinished_rows(paths["data"]["etf_db"], tickers, cutoff)
        print(f"Removed {removed} unfinished current-session rows", flush=True)
        return

    refresher = MarketDataRefresher(
        db_path=paths["data"]["etf_db"],
        etfs_file="config/nasdaq.json",
        tracked_tickers_override=tickers,
        fetcher=CompletedSessionProvider(create_market_data_provider(), cutoff),
    )
    if not refresher.db_only:
        raise SystemExit("Refresher is not in database-only mode.")

    def progress(state) -> None:
        if state.get("phase") == "refreshing":
            detail = str(state.get("detail", ""))
            count = detail.split("/", 1)[0]
            if count.isdigit() and int(count) % 25 == 0:
                print(detail, flush=True)

    result = refresher.refresh_market_data(
        depth=180,
        stale_after_days=0,
        force=False,
        max_workers=2,
        rebuild_shortlist=False,
        progress_callback=progress,
    )
    removed = remove_unfinished_rows(paths["data"]["etf_db"], tickers, cutoff)
    print(
        json.dumps(
            {
                key: result.get(key)
                for key in (
                    "requested",
                    "refreshed",
                    "failed",
                    "latest_market_date",
                    "fresh_tickers",
                    "tracked_tickers",
                    "errors",
                )
            }
            | {"unfinished_rows_removed": removed},
            indent=2,
        ),
        flush=True,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    prepare_parser = actions.add_parser("prepare", help="Resume the five-year download")
    prepare_parser.add_argument(
        "--stage-dir",
        help="Download to a staging directory without updating dashboard history",
    )
    top_up_parser = actions.add_parser("top-up", help="Refresh completed sessions")
    top_up_parser.add_argument("--cleanup-only", action="store_true")
    top_up_parser.add_argument("--cutoff", type=date.fromisoformat)
    args = parser.parse_args(argv)
    if args.action == "prepare":
        prepare(args)
    else:
        top_up(args)


if __name__ == "__main__":
    main()
