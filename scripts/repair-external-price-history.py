"""Reconcile Nasdaq Parquet histories from newer rows in the local database."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from ETF_screener.config_loader import get_paths
from ETF_screener.database import MarketDatabase
from ETF_screener.indicators import add_indicators
from ETF_screener.market_data_service import MarketDataRefresher
from ETF_screener.storage import ParquetStorage


ROOT = Path(__file__).resolve().parents[1]


def reconcile(*, apply: bool = False, symbol: str | None = None) -> dict[str, int]:
    paths = get_paths()
    if paths.get("storage_mode") != "external":
        raise RuntimeError("External storage mode is required for Parquet repair")
    db_path = Path(paths["data"]["etf_db"])
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    symbols = set(json.loads((ROOT / "config/nasdaq.json").read_text(encoding="utf-8")))
    if symbol is not None:
        if symbol.upper() not in symbols:
            raise ValueError(f"{symbol} is not in the Nasdaq catalogue")
        symbols = {symbol.upper()}
    storage = ParquetStorage()
    counts = {"checked": 0, "behind": 0, "repaired": 0}

    with MarketDatabase(db_path=str(db_path)) as db:
        latest = db.get_ticker_latest_dates()
        for symbol in sorted(symbols & latest.keys()):
            counts["checked"] += 1
            file_path = storage.data_dir / f"{symbol.lower()}_data.parquet"
            external_day = None
            if file_path.is_file():
                dates = pd.read_parquet(file_path, columns=["Date"])["Date"]
                if not dates.empty:
                    external_day = pd.to_datetime(dates.max()).date()
            if external_day is not None and external_day >= pd.Timestamp(latest[symbol]).date():
                continue
            counts["behind"] += 1
            print(
                f"{symbol}: local {latest[symbol]}, "
                f"Parquet {external_day.isoformat() if external_day else 'missing'}",
                flush=True,
            )
            if apply:
                external = storage.load_etf_data(symbol)
                local = db.get_etf_data(symbol)
                external = MarketDataRefresher._normalize_price_frame(external)
                local = MarketDataRefresher._normalize_price_frame(local)
                merged = MarketDataRefresher._normalize_price_frame(
                    pd.concat([external, local], ignore_index=True)
                )
                storage.save_etf_data(add_indicators(merged), symbol)
                counts["repaired"] += 1
            if counts["checked"] % 500 == 0:
                print(json.dumps(counts), flush=True)
    print(json.dumps(counts), flush=True)
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Write repaired Parquet histories")
    parser.add_argument("--symbol", help="Inspect or repair one Nasdaq ticker")
    args = parser.parse_args()
    reconcile(apply=args.apply, symbol=args.symbol)
