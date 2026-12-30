"""Register a Yahoo ticker in a market's refresh catalogue."""

import argparse
import json
from pathlib import Path
import re

from ETF_screener.continuous_runner import _blacklist_tickers
from ETF_screener.market_catalogue import catalogue_lock, write_catalogue_json


ROOT = Path(__file__).resolve().parents[1]
MARKETS = {
    "nasdaq": ("Nasdaq / United States", "United States", "USD"),
    "xetra": ("Xetra / Germany", "Germany", "EUR"),
    "sweden": ("Stockholm / Sweden", "Sweden", "SEK"),
    "norway": ("Oslo / Norway", "Norway", "NOK"),
    "denmark": ("Copenhagen / Denmark", "Denmark", "DKK"),
}
MARKET_SUFFIXES = {"xetra": ".DE", "sweden": ".ST", "norway": ".OL", "denmark": ".CO"}
YAHOO_TICKER = re.compile(r"[A-Z0-9][A-Z0-9\-]{0,14}(?:\.[A-Z]{1,4})?")


def add_ticker(root: Path, market: str, ticker: str, *, name: str, asset_class: str) -> bool:
    ticker = ticker.strip().upper()
    if not YAHOO_TICKER.fullmatch(ticker):
        raise ValueError(f"Invalid Yahoo ticker: {ticker!r}")
    suffix = MARKET_SUFFIXES.get(market)
    if suffix and not ticker.endswith(suffix):
        raise ValueError(f"Use a Yahoo ticker ending in {suffix} for {market}.")
    if market == "nasdaq" and "." in ticker:
        raise ValueError("Use a Nasdaq Yahoo ticker without an exchange suffix.")
    if ticker in _blacklist_tickers():
        raise ValueError(f"{ticker} is blacklisted for market refresh.")

    catalogue_path = root / "config" / f"{market}.json"
    with catalogue_lock(root, market):
        raw_catalogue = catalogue_path.read_text(encoding="utf-8")
        catalogue = json.loads(raw_catalogue)
        if ticker in catalogue:
            existing = catalogue[ticker]
            if isinstance(existing, dict) and existing.get("status", "active") != "active":
                raise ValueError(f"{ticker} is already in {market} with status {existing['status']!r}.")
            return False
        exchange, country, currency = MARKETS[market]
        catalogue[ticker] = {
            "status": "active",
            "name": name.strip() or ticker,
            "security_name": name.strip() or ticker,
            "symbol": ticker.split(".")[0],
            "yahoo_symbol": ticker,
            "exchange": exchange,
            "country": country,
            "currency": currency,
            "asset_class": asset_class,
            "is_etf": asset_class == "ETF",
            "source": "manual",
        }
        write_catalogue_json(catalogue_path, catalogue, newline="\n" if raw_catalogue.endswith("\n") else "")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", choices=MARKETS)
    parser.add_argument("ticker")
    parser.add_argument("--name", default="")
    parser.add_argument("--etf", action="store_true", help="Register an ETF instead of a share.")
    args = parser.parse_args()
    try:
        added = add_ticker(
            ROOT, args.market, args.ticker, name=args.name,
            asset_class="ETF" if args.etf else "SHARES",
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    ticker = args.ticker.strip().upper()
    print(f"Added {ticker} to {args.market}." if added else f"{ticker} is already listed in {args.market}.")


if __name__ == "__main__":
    main()
