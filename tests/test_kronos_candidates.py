"""Automatic candidate selection uses only eligible, recent local histories."""

import json

import pandas as pd

from ETF_screener.kronos_candidates import scan_candidates


def test_scan_candidates_filters_and_ranks_local_histories(tmp_path):
    config = tmp_path / "config"
    prices = tmp_path / "prices"
    config.mkdir()
    prices.mkdir()
    (config / "nasdaq.json").write_text(
        json.dumps(
            {
                "AAA": {"status": "active", "asset_class": "SHARES"},
                "BBB": {"status": "active", "asset_class": "SHARES"},
                "OLD": {"status": "active", "asset_class": "SHARES"},
                "ETF": {"status": "active", "asset_class": "SHARES", "is_etf": True},
            }
        )
    )

    def save(symbol, end, spread):
        dates = pd.bdate_range(end=end, periods=40)
        pd.DataFrame(
            {
                "Date": dates,
                "Open": 20.0,
                "High": 20.0 + spread,
                "Low": 20.0 - spread,
                "Close": 20.0,
                "Volume": 100_000,
            }
        ).to_parquet(prices / f"{symbol.lower()}_data.parquet")

    save("AAA", "2026-11-20", 2.0)
    save("BBB", "2026-11-20", 1.0)
    save("OLD", "2026-10-30", 4.0)
    save("ETF", "2026-11-20", 5.0)
    selected, summary = scan_candidates(
        "nasdaq",
        prices,
        config,
        lookback=30,
        max_stocks=1,
        min_turnover=1_000_000,
        min_price=5,
    )
    assert [row["ticker"] for row in selected] == ["AAA"]
    assert summary["eligible_count"] == 2
    assert summary["selected_count"] == 1
    assert "30 bars" in summary["selection"]
