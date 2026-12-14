"""Build a Nasdaq or Swedish stock universe from its market sources."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import string
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SOURCE_URL = "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"
ROOT = Path(__file__).resolve().parents[1]
NASDAQ_URL = "https://api.nasdaq.com/api/nordic/screener/shares"
SPOTLIGHT_SEARCH_URL = (
    "https://www.spotlightstockmarket.com/Umbraco/api/companyapi/CompanySimpleSearch"
)
SPOTLIGHT_PAGE = "https://www.spotlightstockmarket.com"
INCLUDE_TOKENS = (
    "COMMON STOCK",
    "COMMON SHARES",
    "ORDINARY SHARE",
    "ORDINARY SHARES",
    "AMERICAN DEPOSITARY SHARES",
    "ADS",
)
EXCLUDE_TOKENS = (
    "WARRANT",
    "UNIT",
    "RIGHT",
    "PREFERRED",
    "NOTES",
    "BOND",
    "DEPOSITARY SHARE",
    "ACQUISITION",
    "BLANK CHECK",
)


def _fetch_source_text(url: str) -> str:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


def _clean_name(security_name: str, symbol: str) -> str:
    base = str(security_name or "").split(" - ", 1)[0].strip()
    return base or str(symbol or "").strip().upper()


def _include_row(row: dict[str, str]) -> bool:
    symbol = str(row.get("Symbol") or "").strip().upper()
    if not symbol or symbol.startswith("FILE CREATION TIME"):
        return False

    if str(row.get("Test Issue") or "").strip().upper() != "N":
        return False
    if str(row.get("ETF") or "").strip().upper() == "Y":
        return False
    if str(row.get("NextShares") or "").strip().upper() == "Y":
        return False

    financial_status = str(row.get("Financial Status") or "").strip().upper()
    if financial_status not in {"", "N"}:
        return False

    security_name = str(row.get("Security Name") or "").strip()
    upper_name = security_name.upper()
    if not any(token in upper_name for token in INCLUDE_TOKENS):
        return False
    if any(token in upper_name for token in EXCLUDE_TOKENS):
        return False
    return True


def build_universe(text: str) -> dict[str, dict[str, object]]:
    reader = csv.DictReader(io.StringIO(text), delimiter="|")
    payload: dict[str, dict[str, object]] = {}
    for row in reader:
        if not _include_row(row):
            continue
        symbol = str(row.get("Symbol") or "").strip().upper()
        security_name = str(row.get("Security Name") or "").strip()
        payload[symbol] = {
            "status": "active",
            "name": _clean_name(security_name, symbol),
            "security_name": security_name,
            "symbol": symbol,
            "yahoo_symbol": symbol,
            "exchange": "Nasdaq / United States",
            "country": "United States",
            "market": "NASDAQ",
            "currency": "USD",
            "asset_class": "SHARES",
            "market_category": str(row.get("Market Category") or "").strip(),
            "financial_status": str(row.get("Financial Status") or "").strip() or "N",
            "round_lot_size": str(row.get("Round Lot Size") or "").strip(),
            "source": SOURCE_URL,
        }
    return dict(sorted(payload.items()))


def _request(url: str, *, form: dict[str, str] | None = None) -> str:
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    if form is not None:
        payload = urlencode(form).encode("utf-8")
        request = Request(url, data=payload, headers=headers, method="POST")
    else:
        request = Request(url, headers=headers)
    with urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


def _nasdaq_first_north() -> dict[str, dict[str, object]]:
    query = urlencode(
        {"category": "FIRST_NORTH", "tableonly": "false", "market": "STO"}
    )
    payload = json.loads(_request(f"{NASDAQ_URL}?{query}"))
    rows = payload.get("data", {}).get("instrumentListing", {}).get("rows", [])
    result = {}
    for row in rows:
        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol or str(row.get("assetClass") or "").upper() != "SHARES":
            continue
        result[f"{symbol}.ST"] = {
            "status": "active",
            "name": str(row.get("fullName") or symbol).strip(),
            "symbol": symbol,
            "yahoo_symbol": f"{symbol}.ST",
            "exchange": "Nasdaq First North Stockholm / Sweden",
            "country": "Sweden",
            "market": "FIRST_NORTH_STO",
            "currency": str(row.get("currency") or "SEK"),
            "asset_class": "SHARES",
            "isin": str(row.get("isin") or ""),
            "orderbook_id": str(row.get("orderbookId") or ""),
            "source": f"{NASDAQ_URL}?{query}",
        }
    return result


def _spotlight_urls() -> dict[str, str]:
    # The directory returns up to 135 rows per request. Prefix searches expose
    # the complete directory without relying on an undocumented page parameter.
    searches = [a + b for a in string.ascii_lowercase for b in string.ascii_lowercase]
    urls: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = {
            pool.submit(
                _request,
                SPOTLIGHT_SEARCH_URL,
                form={"searchText": prefix, "lang": "en-US", "getAll": "true"},
            ): prefix
            for prefix in searches
        }
        for future in as_completed(futures):
            try:
                payload = json.loads(future.result())
            except Exception:
                continue
            for row in payload.get("results", []):
                url = str(row.get("url") or "").strip()
                match = re.search(r"InstrumentId=([^&\"']+)", url, re.IGNORECASE)
                if match:
                    urls[match.group(1)] = str(row.get("heading") or "").strip()
    return urls


def _spotlight() -> dict[str, dict[str, object]]:
    urls = _spotlight_urls()
    result: dict[str, dict[str, object]] = {}

    def fetch(item: tuple[str, str]) -> tuple[str, str, str] | None:
        instrument_id, name = item
        try:
            html = _request(
                f"{SPOTLIGHT_PAGE}/en/companies/irabout/?InstrumentId={instrument_id}"
            )
        except Exception:
            return None
        match = re.search(r'"Symbol"\s*:\s*"([^"\\]+)"', html)
        symbol = match.group(1).strip().upper() if match else ""
        return instrument_id, name, symbol

    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = [pool.submit(fetch, item) for item in urls.items()]
        for future in as_completed(futures):
            row = future.result()
            if not row:
                continue
            instrument_id, name, symbol = row
            if not symbol or symbol in {"-", "N/A"}:
                continue
            yahoo_symbol = f"{symbol}.ST"
            result[yahoo_symbol] = {
                "status": "active",
                "name": name or symbol,
                "symbol": symbol,
                "yahoo_symbol": yahoo_symbol,
                "exchange": "Spotlight Stock Market / Sweden",
                "country": "Sweden",
                "market": "SPOTLIGHT_STO",
                "currency": "SEK",
                "asset_class": "SHARES",
                "instrument_id": instrument_id,
                "source": f"{SPOTLIGHT_PAGE}/en/market-overview/our-companies/",
            }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", choices=("nasdaq", "sweden"))
    parser.add_argument(
        "--output",
        type=Path,
        help="Output JSON path (defaults to config/<market>.json)",
    )
    args = parser.parse_args()

    output_path = args.output or ROOT / "config" / f"{args.market}.json"
    if args.market == "nasdaq":
        payload = build_universe(_fetch_source_text(SOURCE_URL))
        added = None
    else:
        existing = json.loads(output_path.read_text(encoding="utf-8"))
        payload = dict(existing)
        payload.update(_nasdaq_first_north())
        payload.update(_spotlight())
        payload = dict(sorted(payload.items()))
        added = len(payload) - len(existing)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2)
    if args.market == "sweden":
        serialized += "\n"
    output_path.write_text(serialized, encoding="utf-8")
    print(f"Wrote {len(payload)} {args.market} symbols to {output_path}")
    if added is not None:
        print(f"Added {added} symbols from First North and Spotlight")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
