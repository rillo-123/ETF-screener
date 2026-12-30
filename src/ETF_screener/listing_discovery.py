"""Discover newly listed symbols from the exchanges used by the server."""

import csv
from datetime import datetime, timedelta, timezone
from html import unescape
import io
import json
from pathlib import Path
import re
from typing import Callable

import requests

from ETF_screener.continuous_runner import _blacklist_tickers
from ETF_screener.market_catalogue import catalogue_lock, write_catalogue_json


NASDAQ = "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"
XETRA = (
    "https://www.cashmarket.deutsche-boerse.com/resource/blob/"
    "1528/b52ea43a2edac92e8283d40645d1c076/data/t7-xetr-allTradableInstruments.csv"
)
STOCKHOLM = "https://api.nasdaq.com/api/nordic/screener/shares?category={}&tableonly=false&market=STO"
COPENHAGEN = STOCKHOLM.removesuffix("STO") + "CPH"
OSLO = "https://bstockb.com/stocks?m=oslo"
CHECK_INTERVAL = timedelta(hours=1)
YAHOO_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9-]{0,14}")
OTHER_SECURITIES = re.compile(r"\b(depositary|depository|ads|adr|rights?|units?|warrants?|preferred|when issued)\b", re.I)
COMMON_SHARES = re.compile(r"\b(common (stock|shares?)|ordinary shares?)\b", re.I)


def _nasdaq(text: str, *, include_other_securities: bool = False) -> dict[str, dict]:
    records = {}
    for row in csv.DictReader(io.StringIO(text), delimiter="|"):
        symbol = row["Symbol"]
        if row["Test Issue"] != "N" or not YAHOO_SYMBOL.fullmatch(symbol):
            continue
        name = row["Security Name"]
        description = name.rsplit(" - ", 1)[-1]
        if row["ETF"] == "Y":
            asset = "ETF"
        elif row["ETF"] == "N" and COMMON_SHARES.search(description) and not OTHER_SECURITIES.search(description):
            asset = "SHARES"
        elif include_other_securities:
            asset = "OTHER"
        else:
            continue
        records[symbol] = {
            "name": name, "security_name": name, "symbol": symbol,
            "asset_class": asset, "market_category": row["Market Category"],
            "exchange": "Nasdaq / United States", "country": "United States", "currency": "USD",
        }
    return records


def _xetra(text: str) -> dict[str, dict]:
    market, _, table = text.lstrip("\ufeff").split("\n", 2)
    if market.strip() != "Market:;XETR":
        raise ValueError("Expected the Xetra instrument file")
    asset_types = {"CS": "SHARES", "ETF": "ETF", "ETC": "ETC", "ETN": "ETN"}
    records = {}
    for row in csv.DictReader(io.StringIO(table), delimiter=";"):
        symbol = row["Mnemonic"]
        asset = asset_types.get(row["Instrument Type"])
        if (row["Instrument Status"] != "Active" or row["Product Status"] != "Active"
                or not asset or not YAHOO_SYMBOL.fullmatch(symbol)):
            continue
        records[f"{symbol}.DE"] = {
            "name": row["Instrument"], "symbol": symbol, "isin": row["ISIN"],
            "asset_class": asset, "exchange": "Xetra / Germany", "country": "Germany",
            "currency": row["Settlement Currency"],
        }
    return records


def _nordic_shares(
    text: str, *, suffix: str, currency: str, exchange: str, country: str,
) -> dict[str, dict]:
    records = {}
    rows = json.loads(text)["data"]["instrumentListing"]["rows"]
    for row in rows:
        symbol = "-".join(row["symbol"].upper().split())
        if row["assetClass"] != "SHARES" or row["currency"] != currency or not YAHOO_SYMBOL.fullmatch(symbol):
            continue
        records[f"{symbol}.{suffix}"] = {
            "name": row["fullName"], "symbol": row["symbol"], "isin": row["isin"],
            "asset_class": "SHARES", "exchange": exchange,
            "country": country, "currency": currency, "orderbook_id": row["orderbookId"],
        }
    return records


def _sweden(text: str) -> dict[str, dict]:
    return _nordic_shares(
        text, suffix="ST", currency="SEK", exchange="Nasdaq Stockholm / Sweden", country="Sweden",
    )


def _denmark(text: str) -> dict[str, dict]:
    return _nordic_shares(
        text, suffix="CO", currency="DKK", exchange="Nasdaq Copenhagen / Denmark", country="Denmark",
    )


def _norway(text: str) -> dict[str, dict]:
    records = {}
    for symbol, name in re.findall(
        r'<a\s+href="/([a-z0-9-]+)\.ol-stock"[^>]*>\s*([^<]+)<span>\s*\1\.OL\s*</span>',
        text, re.IGNORECASE,
    ):
        symbol = symbol.upper()
        if not YAHOO_SYMBOL.fullmatch(symbol):
            continue
        records[f"{symbol}.OL"] = {
            "name": unescape(name).strip(), "symbol": symbol, "asset_class": "SHARES",
            "exchange": "Oslo / Norway", "country": "Norway", "currency": "NOK",
        }
    return records


FEEDS: dict[str, tuple[str, str, Callable[[str], dict[str, dict]]]] = {
    "nasdaq": ("nasdaq", NASDAQ, _nasdaq),
    "xetra": ("xetra", XETRA, _xetra),
    "stockholm": ("sweden", STOCKHOLM.format("MAIN_MARKET"), _sweden),
    "first-north-stockholm": ("sweden", STOCKHOLM.format("FIRST_NORTH"), _sweden),
    "oslo": ("norway", OSLO, _norway),
    "copenhagen": ("denmark", COPENHAGEN.format("MAIN_MARKET"), _denmark),
    "first-north-copenhagen": ("denmark", COPENHAGEN.format("FIRST_NORTH"), _denmark),
}


def _fetch(url: str) -> str:
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=(5, 15))
    response.raise_for_status()
    try:
        return response.content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return response.content.decode("cp1252")


def _sync_feed(root: Path, key: str, now: datetime, blacklist: set[str]) -> None:
    market, url, parse = FEEDS[key]
    path = root / "logs" / "listing-discovery" / f"{key}.json"
    catalogue_path = root / "config" / f"{market}.json"
    with catalogue_lock(root, market):
        state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        if state and now - datetime.fromisoformat(state["checked_at"]) < CHECK_INTERVAL:
            return
        listings = parse(_fetch(url))
        if not listings:
            raise ValueError("Listing feed contained no supported symbols")
        if state:
            seen = set(state["seen"])
        else:
            seen = set() if market in {"norway", "denmark"} else set(listings)
        catalogue_text = catalogue_path.read_text(encoding="utf-8")
        catalogue = json.loads(catalogue_text)
        additions = sorted(listings.keys() - seen - catalogue.keys() - blacklist)
        for ticker in additions:
            entry = listings[ticker]
            catalogue[ticker] = {
                **entry, "status": "active", "yahoo_symbol": ticker,
                "is_etf": entry["asset_class"] == "ETF", "source": url, "discovered_listing": True,
            }
        if additions:
            newline = "\n" if catalogue_text.endswith("\n") else ""
            write_catalogue_json(catalogue_path, catalogue, newline=newline)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_catalogue_json(path, {"checked_at": now.isoformat(), "seen": sorted(seen | listings.keys())})
        if not state:
            print(f"Listing discovery for {key} recorded {len(listings)} baseline symbols.", flush=True)
        if additions:
            print(f"Listing discovery for {key} added {len(additions)} symbols.", flush=True)


def discover_listings(root: Path, markets: list[str], now: datetime | None = None) -> None:
    checked_at = now or datetime.now(timezone.utc)
    blacklist = _blacklist_tickers()
    for key, (market, _, _) in FEEDS.items():
        if market not in markets:
            continue
        try:
            _sync_feed(root, key, checked_at, blacklist)
        except (OSError, ValueError, TypeError, KeyError, requests.RequestException) as exc:
            print(f"Could not check new listings for {key}: {exc}", flush=True)
