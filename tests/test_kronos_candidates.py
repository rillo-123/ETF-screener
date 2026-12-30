"""Automatic candidate selection uses only eligible, recent local histories."""

import json

import pandas as pd

from ETF_screener.kronos_candidates import candidate_metrics, scan_candidates


def test_recent_gain_gate_uses_exact_trading_session_window():
    close = [10 * 1.006 ** day for day in range(80)]
    frame = pd.DataFrame({
        "Date": pd.bdate_range("2026-01-01", periods=80),
        "Open": close,
        "High": [price + 0.5 for price in close],
        "Low": [price - 0.5 for price in close],
        "Close": close,
        "Volume": [100_000] * 80,
    })
    settings = dict(
        lookback=70, min_turnover=1_000_000, min_price=5,
        min_volume_ratio=1, max_drawdown_pct=20,
        min_20d_return_pct=0, max_20d_return_pct=1000,
        min_range_pct=2, recent_gain_days=20,
    )
    accepted, _ = candidate_metrics(frame, min_recent_gain_pct=10, **settings)
    rejected, _ = candidate_metrics(frame, min_recent_gain_pct=15, **settings)
    assert accepted is not None
    assert accepted["recent_gain_pct"] == round((1.006 ** 20 - 1) * 100, 4)
    assert rejected is None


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
                "HOT": {"status": "active", "asset_class": "SHARES"},
                "EXP": {"status": "active", "asset_class": "SHARES"},
                "RISK": {"status": "active", "asset_class": "SHARES"},
                "FALL": {"status": "active", "asset_class": "SHARES"},
                "QUIET": {"status": "active", "asset_class": "SHARES"},
                "BROKEN": {"status": "active", "asset_class": "SHARES"},
                "BADHIGH": {"status": "active", "asset_class": "SHARES"},
                "OLD": {"status": "active", "asset_class": "SHARES"},
                "ETF": {"status": "active", "asset_class": "SHARES", "is_etf": True},
            }
        )
    )

    def save(
        symbol,
        end,
        spread,
        recent_volume=100_000,
        final_close=20.0,
        broken=False,
        bad_high=False,
    ):
        dates = pd.bdate_range(end=end, periods=70)
        close = [18.0 + index * 2 / 69 for index in range(69)] + [final_close]
        if broken:
            close[45] *= 20
        high = [value + spread for value in close]
        if bad_high:
            high[45] = close[45] * 20
        pd.DataFrame(
            {
                "Date": dates,
                "Open": close,
                "High": high,
                "Low": [value - spread for value in close],
                "Close": close,
                "Volume": [100_000] * 65 + [recent_volume] * 5,
            }
        ).to_parquet(prices / f"{symbol.lower()}_data.parquet")

    save("AAA", "2026-11-20", 2.0, recent_volume=200_000)
    save("BBB", "2026-11-20", 5.0, recent_volume=120_000)
    save("HOT", "2026-11-20", 5.0, recent_volume=300_000, final_close=25.0)
    save("EXP", "2026-11-20", 5.0, recent_volume=300_000, final_close=55.0)
    save("RISK", "2026-11-20", 4.0, recent_volume=300_000, final_close=10.0)
    save("FALL", "2026-11-20", 2.0, recent_volume=400_000, final_close=18.0)
    save("QUIET", "2026-11-20", 0.1, recent_volume=500_000)
    save("BROKEN", "2026-11-20", 2.0, recent_volume=500_000, broken=True)
    save("BADHIGH", "2026-11-20", 2.0, recent_volume=500_000, bad_high=True)
    save("OLD", "2026-10-30", 4.0, recent_volume=400_000)
    save("ETF", "2026-11-20", 5.0, recent_volume=500_000)
    selected, summary = scan_candidates(
        "nasdaq",
        prices,
        config,
        lookback=30,
        max_stocks=1,
        min_turnover=1_000_000,
        min_price=5,
        max_price=50,
        min_volume_ratio=1,
        max_drawdown_pct=25,
        min_20d_return_pct=0,
        max_20d_return_pct=20,
        min_range_pct=2,
    )
    assert [row["ticker"] for row in selected] == ["AAA"]
    assert selected[0]["volume_ratio"] == 2.0
    assert selected[0]["return_20d_pct"] > 0
    assert selected[0]["return_50d_pct"] > 0
    assert selected[0]["drawdown_pct"] < 25
    assert summary["eligible_count"] == 2
    assert summary["skipped_discontinuous_histories"] == 2
    assert summary["selected_count"] == 1
    assert summary["max_20d_return_pct"] == 20
    assert summary["rejection_counts"]["max_20d_return_pct"] == 1
    assert summary["rejection_counts"]["max_price"] == 1
    assert summary["rejection_counts"].get("missing_history", 0) == 0
    assert "30 bars" in summary["selection"]


def test_refreshed_ticker_requires_exact_date_and_current_catalogue(tmp_path):
    from ETF_screener.database import MarketDatabase
    from ETF_screener.kronos_candidates import eligible_refreshed_ticker

    catalogue = tmp_path / "nasdaq.json"
    catalogue.write_text('{"AAA":{"asset_class":"SHARES"}}')
    dates = pd.bdate_range(end="2026-12-18", periods=80)
    frame = pd.DataFrame({
        "Date": dates, "Open": 10., "High": 11., "Low": 9.,
        "Close": [10 + i / 100 for i in range(len(dates))],
        "Volume": 200000,
    })
    price_db = tmp_path / "prices.sqlite3"
    with MarketDatabase(db_path=str(price_db)) as database:
        database.insert_dataframe(frame, "AAA")
    options = dict(lookback=70, min_turnover=1000000, min_price=5,
                   min_volume_ratio=1, max_drawdown_pct=20, min_20d_return_pct=0,
                   min_range_pct=2)

    def check(day):
        return eligible_refreshed_ticker("nasdaq", "AAA", day, price_db, tmp_path, options)

    assert check("2026-12-18") is not None
    assert check("2026-12-17") is not None
    assert check("2026-12-19") is None
    catalogue.write_text("{}")
    assert check("2026-12-18") is None


def test_live_history_uses_parquet_for_warmup_and_requires_sqlite_session(tmp_path):
    from ETF_screener.database import MarketDatabase, read_kronos_history

    dates = pd.bdate_range(end="2026-12-23", periods=270)
    older = pd.DataFrame({
        "Date": dates, "Open": 100., "High": 101., "Low": 99., "Close": 100.,
        "Volume": 200000,
    })
    older.to_parquet(tmp_path / "aaa_data.parquet")
    latest = older.iloc[-252:-1].copy()
    latest["Close"] = 100.5
    db_path = tmp_path / "prices.sqlite3"
    with MarketDatabase(db_path=str(db_path)) as database:
        database.insert_dataframe(latest, "AAA")
    wanted = dates[-2].date().isoformat()
    result = read_kronos_history(db_path, "AAA", wanted, tmp_path, 256)
    assert len(result) == 269
    assert result.iloc[0].Close == 100
    assert result.iloc[-1].Close == 100.5
    assert result.iloc[-1].Date == dates[-2]
    unavailable = read_kronos_history(db_path, "AAA", "2026-12-23", tmp_path, 256)
    assert unavailable.iloc[-1].Date == dates[-2]
    assert len(unavailable) < 256
