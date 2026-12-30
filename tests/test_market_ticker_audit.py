import importlib.util
import json
from pathlib import Path

from ETF_screener import continuous_runner


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit-market-tickers.py"
SPEC = importlib.util.spec_from_file_location("audit_market_tickers", SCRIPT)
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def test_missing_sweden_symbols_are_reviewed_only_for_covered_venues(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    (config / "sweden.json").write_text(json.dumps({
        "MOVED.ST": {"market": "STO"},
        "OLD.ST": {"market": "FIRST_NORTH_STO"},
        "SPOT.ST": {"market": "SPOTLIGHT_STO"},
        "HIDDEN.ST": {"market": "STO", "status": "delisted"},
    }))
    monkeypatch.setattr(audit, "FEEDS", {
        "main": ("sweden", "main", lambda text: {"PRESENT.ST": {}}),
        "growth": ("sweden", "growth", lambda text: {"MOVED.ST": {}}),
    })
    monkeypatch.setattr(audit, "_fetch", lambda url: "")
    rows = audit.audit_market(tmp_path, "sweden", set(), "2026-12-30")
    assert {row["ticker"]: row["audit_status"] for row in rows} == {
        "HIDDEN.ST": "excluded",
        "MOVED.ST": "listed",
        "OLD.ST": "missing_from_feed",
        "SPOT.ST": "outside_feed_coverage",
    }


def test_explicit_delisting_overrides_the_nasdaq_prospect_snapshot(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    catalogue = config / "nasdaq.json"
    catalogue.write_text(json.dumps({"OLD": {"status": "active", "name": "Old Inc"}}))
    stock_list = tmp_path / "stocks.json"
    stock_list.write_text(json.dumps({"tickers": ["OLD", "KEPT"]}))
    monkeypatch.setattr(continuous_runner, "NASDAQ_STOCK_LIST", stock_list)
    monkeypatch.setattr(continuous_runner, "UNIVERSE_FILES", {"nasdaq": catalogue})
    job = continuous_runner.DSLXJob("compression", tmp_path / "unused.dslx", "nasdaq")
    before = continuous_runner._catalogue_fingerprint(stock_list)
    audit.mark_delisted(tmp_path, "nasdaq", "old")
    assert json.loads(catalogue.read_text()) == {"OLD": {"name": "Old Inc", "status": "delisted"}}
    assert continuous_runner._job_catalogue_tickers(job, stock_list, prospects=True) == ["KEPT"]
    assert continuous_runner._catalogue_fingerprint(stock_list) != before
