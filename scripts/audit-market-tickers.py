"""Compare tracked symbols with exchange feeds or explicitly mark a ticker delisted."""

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

import requests

from ETF_screener.continuous_runner import _blacklist_tickers
from ETF_screener.listing_discovery import FEEDS, _fetch, _nasdaq
from ETF_screener.market_catalogue import INACTIVE_STATUSES, catalogue_lock, write_catalogue_json


ROOT = Path(__file__).resolve().parents[1]
MARKETS = ("nasdaq", "xetra", "sweden", "norway", "denmark")
COLUMNS = ("checked_at", "market", "ticker", "name", "catalogue_status", "audit_status")


def audit_market(root: Path, market: str, blacklist: set[str], checked_at: str) -> list[dict]:
    catalogue = json.loads((root / "config" / f"{market}.json").read_text(encoding="utf-8"))
    listed = set()
    for source_market, url, parse in FEEDS.values():
        if source_market != market:
            continue
        text = _fetch(url)
        feed = _nasdaq(text, include_other_securities=True) if market == "nasdaq" else parse(text)
        if not feed:
            raise ValueError(f"No supported symbols returned by {url}")
        listed.update(feed)
    rows = []
    for ticker, entry in sorted(catalogue.items()):
        status = str(entry.get("status", "active")).lower()
        if status in INACTIVE_STATUSES or ticker in blacklist:
            audit_status = "excluded"
        elif ticker in listed:
            audit_status = "listed"
        elif (market == "nasdaq"
              or market == "xetra" and ticker.endswith(".DE")
              or market == "norway" and ticker.endswith(".OL")
              or market == "denmark" and ticker.endswith(".CO")
              or market == "sweden" and entry.get("market") in {"STO", "FIRST_NORTH_STO"}):
            audit_status = "missing_from_feed"
        else:
            audit_status = "outside_feed_coverage"
        rows.append({
            "checked_at": checked_at, "market": market, "ticker": ticker,
            "name": entry.get("name", ticker), "catalogue_status": status, "audit_status": audit_status,
        })
    return rows


def mark_delisted(root: Path, market: str, ticker: str) -> None:
    ticker = ticker.strip().upper()
    path = root / "config" / f"{market}.json"
    with catalogue_lock(root, market):
        raw = path.read_text(encoding="utf-8")
        catalogue = json.loads(raw)
        if ticker not in catalogue:
            raise ValueError(f"{ticker} is not in the {market} catalogue")
        entry = catalogue[ticker]
        if entry.get("status") == "delisted":
            return
        entry["status"] = "delisted"
        write_catalogue_json(path, catalogue, newline="\n" if raw.endswith("\n") else "")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=ROOT / "data/exports/refresh/ticker-audit.csv")
    parser.add_argument("--mark-delisted", nargs=2, metavar=("MARKET", "TICKER"))
    args = parser.parse_args()
    if args.mark_delisted:
        market, ticker = args.mark_delisted
        if market not in MARKETS:
            parser.error(f"Market must be one of {', '.join(MARKETS)}")
        try:
            mark_delisted(ROOT, market, ticker)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        print(f"{ticker.strip().upper()} is marked delisted in {market}.")
        return

    checked_at = datetime.now(timezone.utc).isoformat()
    blacklist = _blacklist_tickers()
    rows = []
    errors = []
    for market in MARKETS:
        try:
            market_rows = audit_market(ROOT, market, blacklist, checked_at)
        except (OSError, ValueError, TypeError, KeyError, requests.RequestException) as exc:
            errors.append(f"{market}: {exc}")
            continue
        counts = Counter(row["audit_status"] for row in market_rows)
        print(f"{market}: {counts['listed']} listed, {counts['missing_from_feed']} missing, "
              f"{counts['excluded']} excluded, {counts['outside_feed_coverage']} outside feed coverage.")
        rows.extend(market_rows)
    if not errors:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.csv.with_suffix(f".{uuid4().hex}.tmp")
        try:
            with temporary.open("w", newline="", encoding="utf-8") as file:
                writer = csv.DictWriter(file, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(rows)
            temporary.replace(args.csv)
        finally:
            temporary.unlink(missing_ok=True)
        print(f"Saved {len(rows)} audit rows to {args.csv}.")
    else:
        raise SystemExit("\n".join(errors))


if __name__ == "__main__":
    main()
