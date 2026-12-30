from datetime import datetime, timedelta, timezone
import json

from ETF_screener import listing_discovery as discovery
from ETF_screener.market_catalogue import registered_tickers


NASDAQ_HEADER = "Symbol|Security Name|Market Category|Test Issue|ETF\n"


def test_listing_discovery_adds_only_symbols_new_to_a_verified_feed(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    catalogue = config / "nasdaq.json"
    original = {"KEPT": {"status": "active"}, "DISABLED": {"status": "inactive"}}
    catalogue.write_text(json.dumps(original))
    baseline = NASDAQ_HEADER + "BASE|Baseline - Common Stock|Q|N|N\n"
    current = baseline + (
        "NEW|New Company - Common Stock|Q|N|N\n"
        "NEWU|New Company - Units|Q|N|N\n"
        "DISABLED|Disabled Company - Common Stock|Q|N|N\n"
        "BLOCKED|Blocked Company - Common Stock|Q|N|N\n"
        "TEST|Test - Common Stock|Q|Y|N\n"
    )
    polls = iter([baseline, current])
    monkeypatch.setattr(discovery, "_fetch", lambda url: next(polls))
    monkeypatch.setattr(discovery, "_blacklist_tickers", lambda: {"BLOCKED"})
    started = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)

    discovery.discover_listings(tmp_path, ["nasdaq"], started)
    discovery.discover_listings(tmp_path, ["nasdaq"], started + timedelta(minutes=5))
    assert json.loads(catalogue.read_text()) == original

    discovery.discover_listings(tmp_path, ["nasdaq"], started + timedelta(hours=1))
    result = json.loads(catalogue.read_text())
    assert result == {**original, "NEW": result["NEW"]}
    assert set(registered_tickers(catalogue)) == {"NEW"}
    assert result["NEW"]["asset_class"] == "SHARES"
    assert result["NEW"]["source"] == discovery.NASDAQ


def test_xetra_and_stockholm_parsers_map_exchange_symbols_to_yahoo_tickers():
    xetra = (
        "Market:;XETR\nDate Last Update:;30.12.2026\n"
        "Mnemonic;Instrument;Instrument Type;Instrument Status;Product Status;ISIN;Settlement Currency\n"
        "NEWX;New Xetra share;CS;Active;Active;DE123;EUR\n"
        "OLDX;Old Xetra share;CS;Inactive;Active;DE124;EUR\n"
    )
    stockholm = {"data": {"instrumentListing": {"rows": [
        {
            "symbol": "NEWS B", "assetClass": "SHARES", "currency": "SEK",
            "fullName": "New Swedish share", "isin": "SE123", "orderbookId": "TX123",
        },
        {"symbol": "OTHER", "assetClass": "SHARES", "currency": "DKK"},
    ]}}}
    assert list(discovery._xetra(xetra)) == ["NEWX.DE"]
    assert list(discovery._sweden(json.dumps(stockholm))) == ["NEWS-B.ST"]


def test_new_markets_import_their_initial_catalogues(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    for market in ("norway", "denmark"):
        (config / f"{market}.json").write_text("{}")
    copenhagen = json.dumps({"data": {"instrumentListing": {"rows": [{
        "symbol": "TEST B", "assetClass": "SHARES", "currency": "DKK",
        "fullName": "Test Company", "isin": "DK123", "orderbookId": "TX123",
    }]}}})
    feeds = {
        discovery.OSLO: '<a href="/oslo.ol-stock">Oslo &amp; Co <span>OSLO.OL</span></a>',
        discovery.COPENHAGEN.format("MAIN_MARKET"): copenhagen,
        discovery.COPENHAGEN.format("FIRST_NORTH"): copenhagen,
    }
    monkeypatch.setattr(discovery, "_fetch", feeds.__getitem__)
    monkeypatch.setattr(discovery, "_blacklist_tickers", lambda: set())
    discovery.discover_listings(tmp_path, ["norway", "denmark"])
    oslo = registered_tickers(config / "norway.json")
    copenhagen = registered_tickers(config / "denmark.json")
    assert oslo["OSLO.OL"]["name"] == "Oslo & Co"
    assert copenhagen["TEST-B.CO"]["currency"] == "DKK"
