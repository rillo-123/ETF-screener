import json
import os
import re
import logging
import threading
import time
from datetime import datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from ETF_screener import screener_controls
from ETF_screener.dashboard import app_fast
from ETF_screener.dashboard.app_fast import app
from ETF_screener.dashboard.assets import DASHBOARD_SCRIPTS
from ETF_screener.database import ETFDatabase
from ETF_screener.google_drive_exports import build_screen_google_sheet_title
from ETF_screener.indicators import add_indicators
from ETF_screener.storage import ParquetStorage

client = TestClient(app)


def _write_test_dslx_catalog(monkeypatch, tmp_path, *names):
    directory = tmp_path / "strategies" / "dslx"
    directory.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(app_fast, "DSLX_STRATEGY_DIRECTORY", directory)
    for name in names:
        (directory / f"{name}.dslx").write_text(
            f"""strategy {name} {{
  candles timeframe "1d" as regular
  scan latest
  candle green {{ when => is_green }}
  entrystruct {{ green }}
  exitstruct {{ pass }}
}}
""",
            encoding="utf-8",
        )
    return directory


def test_target_quality_summary_weights_overlapping_signal_windows():
    frame = pd.DataFrame(
        [
            {
                "Ticker": "AAA",
                "Target Entries": 2,
                "Target Hits": 1,
                "Target Signal Count": 3,
                "Target Unresolved Entries": 1,
                "Target Speed Score (%)": 33.33,
                "Target Days To Hit": 2.0,
                "Target Exit Return (%)": 0.0,
                "Target Hit Days": [2],
                "Target Exit Returns (%)": [25.0, -25.0],
            },
            {
                "Ticker": "BBB",
                "Target Entries": 1,
                "Target Hits": 1,
                "Target Signal Count": 1,
                "Target Unresolved Entries": 0,
                "Target Speed Score (%)": 100.0,
                "Target Days To Hit": 1.0,
                "Target Exit Return (%)": 25.0,
                "Target Hit Days": [1],
                "Target Exit Returns (%)": [25.0],
            },
        ]
    )

    summary = app_fast._target_quality_summary(frame)

    assert summary["target_entries"] == 3
    assert summary["target_hits"] == 2
    assert summary["target_hit_rate_pct"] == 66.67
    assert summary["target_speed_score_pct"] == 55.55
    assert summary["target_median_days"] == 1.5
    assert summary["target_avg_exit_return_pct"] == 8.33
    assert summary["target_unresolved_entries"] == 1
    assert summary["target_ticker_count"] == 2
    assert summary["target_overlapping_windows"] is True


def _make_fake_ohlcv(ticker: str, n: int = 150) -> pd.DataFrame:
    """Return a deterministic synthetic OHLCV DataFrame for offline testing."""
    rng = np.random.default_rng(seed=42)
    dates = pd.date_range(end="2024-01-01", periods=n, freq="B")
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    close = np.clip(close, 1, None)
    high = close * (1 + rng.uniform(0, 0.02, n))
    low = close * (1 - rng.uniform(0, 0.02, n))
    open_ = close * (1 + rng.normal(0, 0.005, n))
    volume = rng.integers(100_000, 1_000_000, n)
    return pd.DataFrame(
        {
            "Date": dates,
            "Open": open_,
            "High": high,
            "Low": low,
            "Close": close,
            "Volume": volume.astype(float),
        }
    )


def test_tab_bar_visible():
    """Ensure the dashboard exposes the primary workflow tabs."""
    response = client.get("/")
    assert response.status_code == 200
    html = response.text
    script_urls = re.findall(r'<script src="(/static/js/[^\"]+)"', html)
    assert [url.split("?", 1)[0] for url in script_urls] == [
        *(f"/static/js/{name}" for name in DASHBOARD_SCRIPTS),
        "/static/js/browser-log-relay.js",
    ]
    assert all(re.search(r"\?v=\d+$", url) for url in script_urls)
    dashboard_scripts = [client.get(url) for url in script_urls[:-1]]
    log_relay_js = client.get("/static/js/browser-log-relay.js")
    assert all(script.status_code == 200 for script in dashboard_scripts)
    assert log_relay_js.status_code == 200
    dashboard_source = (
        html + "".join(script.text for script in dashboard_scripts) + log_relay_js.text
    )
    assert 'id="dashboard-tabs"' in html
    assert 'id="stratfinder-btn"' not in html
    assert 'id="scan-source-toggle"' in html
    assert 'id="scan-source-xetra"' in html
    assert 'id="scan-source-nasdaq"' in html
    assert 'id="scan-source-sweden"' in html
    assert 'id="scan-source-list"' in html
    assert 'id="scan-source-list-picker"' in html
    assert 'id="auto-export-google-drive"' in html
    assert 'id="list-select"' in html
    assert 'id="list-select-universe-badge"' in html
    assert "SwedeBig (8)" in html
    assert "Sweden Finance (42)" in html
    assert 'id="list-edit-btn"' in html
    assert 'id="page-progress-bar"' in html
    assert 'id="page-phase-progress-bar"' in html
    assert 'id="page-background-progress-bar"' in html
    assert ">Screener<" in html
    assert ">DSLX Editor<" in html
    assert "StratFinder" not in html
    assert 'id="stratfinder-modal"' not in html
    assert 'id="stratfinder-modal-d"' not in html
    assert 'id="stratfinder-modal-exchange"' not in html
    assert 'id="stratfinder-progress"' not in html
    assert 'id="stratfinder-results-panel"' not in html
    assert 'id="stratfinder-summary"' not in html
    assert 'id="stratfinder-results"' not in html
    assert 'id="stratfinder-result-count"' not in html
    assert 'id="export-stratfinder-btn"' not in html
    assert ">Graph Playground<" in html
    assert ">Shortlist<" not in html
    assert ">Query<" not in html
    assert ">Backtester<" in html
    assert 'id="bt-median-return"' in html
    assert (
        'id="bt-target-return-pct" type="number" min="0.1" step="0.1" value="25"'
        in html
    )
    assert (
        'id="bt-target-horizon-days" type="number" min="1" step="1" value="30"' in html
    )
    assert 'id="bt-target-speed-score"' in html
    assert 'id="bt-target-median-days"' in html
    assert 'id="backtest-target-quality-panel"' in html
    assert 'id="backtest-target-quality-body"' in html
    assert 'id="backtest-strategy-list"' in html
    assert 'id="bt-source-saved"' in html
    assert "Only files in <code>strategies/dslx</code> are selectable" in html
    assert 'id="tab-btn-screener" class="tab-btn active' in html
    assert 'id="tab-btn-editor"' in html
    assert 'id="tab-editor"' in html
    assert 'id="global-workspace"' in html
    assert 'id="screen-dsl-editor"' in html
    assert 'id="dslx-strategy-list"' in html
    assert 'id="screen-dslx-file-select"' in html
    assert 'id="screen-dslx-reload-btn"' in html
    assert 'id="screen-dslx-script-status"' in html
    assert 'id="stop-run-btn"' in html
    assert "runEditorScreen" in dashboard_source
    assert "openEditorBacktest" in dashboard_source
    assert "mountPersistentMarketWorkspace" in dashboard_source
    assert "updatePersistentMarketWorkspaceVisibility" in dashboard_source
    assert "loadDslxStrategyFromScreener" in dashboard_source
    assert "reloadSelectedDslxStrategy" in dashboard_source
    assert "await loadDslxStrategyList();" in dashboard_source
    assert "DSLX file list refreshed." in dashboard_source
    assert "setLoadedDslxScript" in dashboard_source
    assert "cancelScan" in dashboard_source
    assert "startBackgroundMarketDataRefresh" in dashboard_source
    assert "refreshStaleInBackground: true" in dashboard_source
    assert 'missing_only: "false"' in dashboard_source
    assert 'fetch("/api/jobs/screen/cancel"' in dashboard_source
    assert 'fetch("/api/jobs/market-refresh/cancel"' in dashboard_source
    assert 'id="tab-query"' not in html
    assert 'id="screen-preset-select"' in html
    assert 'id="screen-dsl-validation"' in html
    assert 'id="screen-preset-name"' in html
    assert 'id="screen-save-preset-btn"' in html
    assert 'id="screen-volume-min"' in html
    assert 'id="screen-volume-max"' in html
    assert 'id="screen-rsi-cross-value"' in html
    assert 'id="screen-rsi-cross-mode"' in html
    assert 'id="screen-stoch-cross-value"' in html
    assert 'id="screen-stoch-cross-mode"' in html
    assert 'id="screen-macd-cross-mode"' in html
    assert 'id="screen-macd-cross-age"' in html
    assert 'id="screen-rsi-cross-age"' in html
    assert 'id="screen-stoch-cross-age"' in html
    assert ">Swarm<" not in html
    assert ">Swarm Lab<" not in html
    assert ">Churner<" not in html
    assert ">Discovery<" not in html
    assert 'id="backtest-chart"' in html
    assert 'id="backtest-table-body"' in html
    assert 'id="backtest-race-fuel"' not in html
    assert 'id="shortlist-grid"' not in html
    assert 'id="tab-btn-query"' not in html
    assert 'id="tab-btn-playbook"' in html
    assert 'id="tab-query"' not in html
    assert 'id="tab-playbook"' in html
    assert 'id="playbook-risk-pct"' in html
    assert 'id="playbook-run-btn"' in html
    assert 'id="playbook-table-body"' in html
    assert 'id="tab-btn-swarm"' not in html
    assert 'id="tab-btn-swarm-lab"' not in html
    assert 'id="tab-swarm"' not in html
    assert 'id="tab-swarm-lab"' not in html
    assert 'id="swarm-canvas"' not in html
    assert 'id="swarm-lab-canvas"' not in html
    assert 'id="export-matches-btn"' in html
    assert "/api/swarm-history" not in dashboard_source
    assert "/api/market-status?" in dashboard_source
    assert 'statusParams.set("stale_after_days", "0")' in dashboard_source
    assert "/api/market-data/refresh?" in dashboard_source
    assert 'refreshParams.set("force", "false")' in dashboard_source
    assert "/static/js/dashboard-loader.js" not in html
    assert "ha_breakout" in html
    assert "supertrend_continuation" not in html
    assert "SWARM_DNA_SCHEMA_VERSION" not in dashboard_source
    assert "SWARM_DNA_CONFIG_PATH" not in dashboard_source
    assert "config/swarm_agent_dna.json" not in dashboard_source
    assert "loadSwarmLab" not in dashboard_source
    assert "/api/swarm-dna/save" not in dashboard_source
    assert "dashboard-loader.js" not in dashboard_source
    assert "swarmLoadingPromise" not in dashboard_source
    assert 'id="list-modal"' in html
    assert 'id="list-modal-grid"' in html
    assert 'id="list-modal-search"' in html
    assert 'id="list-modal-list-select"' in html
    assert 'id="list-modal-name"' in html
    assert 'id="list-modal-delete-btn"' in html


def test_query_catalog_endpoint(monkeypatch):
    class _FakeDb:
        db_path = "fake.db"

        def get_latest_market_date(self):
            return None

    monkeypatch.setattr(app_fast, "get_db", lambda: _FakeDb())
    monkeypatch.setattr(
        app_fast,
        "_cached_dashboard_tickers",
        lambda *_args: ("AAA.DE", "BBB.ST"),
    )

    response = client.get("/api/query/catalog")

    assert response.status_code == 200
    data = response.json()
    assert data["datasets"][0]["key"] == "signal_scan"
    assert data["signal_scan"]["signals"][0]["key"] == "trend_forming"
    assert any(item["key"] == "elusive_dip" for item in data["signal_scan"]["signals"])
    assert data["shortlist"]["labels"] == ["All", "Buy", "Watch", "Skip"]
    assert data["tickers"] == ["AAA.DE", "BBB.ST"]


def test_ucits_catalogue_endpoint_filters_product_facts():
    response = client.get(
        "/api/ucits-catalogue?asset_class=Equity&max_ter_pct=0.22"
        "&distribution_policy=Accumulating"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["data_source"] == "curated catalogue"
    assert [fund["ticker"] for fund in data["funds"]] == [
        "SXR8.DE",
        "EUNL.DE",
        "VWCE.DE",
    ]


def test_fund_finder_page_exposes_catalogue_filters_and_comparison():
    response = client.get("/fund-finder")

    assert response.status_code == 200
    assert "ETF Fund Finder" in response.text
    assert 'id="distribution_policy"' in response.text
    assert "/api/ucits-catalogue/compare" in response.text


def test_ucits_catalogue_comparison_endpoint_keeps_requested_order():
    response = client.get("/api/ucits-catalogue/compare?tickers=VWCE.DE,SXR8.DE")

    assert response.status_code == 200
    assert [fund["ticker"] for fund in response.json()["funds"]] == [
        "VWCE.DE",
        "SXR8.DE",
    ]


def test_query_run_endpoint_reads_price_history_from_service(monkeypatch, tmp_path):
    storage = ParquetStorage(data_dir=str(tmp_path / "parquet"))
    db = app_fast.ETFDatabase(db_path=str(tmp_path / "etfs.db"))
    frame = pd.DataFrame(
        {
            "Date": pd.date_range("2026-01-01", periods=4, freq="D"),
            "Open": [10.0, 11.0, 12.0, 13.0],
            "High": [10.5, 11.5, 12.5, 13.5],
            "Low": [9.5, 10.5, 11.5, 12.5],
            "Close": [10.2, 11.2, 12.2, 13.2],
            "Volume": [1000, 1100, 1200, 1300],
            "Dividends": [0.0, 0.0, 0.0, 0.0],
            "EMA_50": [9.9, 10.9, 11.9, 12.9],
            "Supertrend": [9.8, 10.8, 11.8, 12.8],
            "Signal": [0, 0, 1, 0],
        }
    )
    storage.save_etf_data(frame, "AAA.DE")
    service = app_fast.ETFQueryService(db=db, storage=storage)
    monkeypatch.setattr(app_fast, "get_query_service", lambda: service)

    response = client.get(
        "/api/query/run?dataset=price_history&ticker=AAA.DE&days=2&columns=date,close"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["dataset"] == "price_history"
    assert data["source"] == "parquet"
    assert data["row_count"] == 2
    assert data["columns"] == ["date", "close"]
    assert [row["close"] for row in data["rows"]] == [12.2, 13.2]


def test_query_run_endpoint_executes_signal_scan_and_refreshes_if_needed(monkeypatch):
    class _FakeService:
        def run_query(self, dataset, **kwargs):
            assert dataset == "signal_scan"
            assert kwargs["source"] == "sweden"
            assert kwargs["signal"] == "trend_weakening"
            assert kwargs["min_reliability"] == 6.5
            assert kwargs["signal_age_max"] == 2
            return {
                "dataset": "signal_scan",
                "source": "sweden",
                "row_count": 1,
                "returned_rows": 1,
                "columns": ["ticker", "reliability_score"],
                "rows": [{"ticker": "XACT.ST", "reliability_score": 7.3}],
                "summary": {
                    "signal": "trend_weakening",
                    "signal_label": "Trend Weakening",
                    "latest_market_date": "2026-06-15",
                },
            }

    class _FakeDb:
        db_path = "fake.db"

    class _FakeRefresher:
        def __init__(self, *args, **kwargs):
            self.kwargs = kwargs

        def get_status(self, stale_after_days=0):
            assert stale_after_days == 0
            return {
                "latest_market_date": "2026-06-13",
                "is_stale": True,
                "stale_tickers": 2,
            }

    monkeypatch.setattr(app_fast, "get_query_service", lambda: _FakeService())
    monkeypatch.setattr(app_fast, "get_db", lambda: _FakeDb())
    monkeypatch.setattr(app_fast, "MarketDataRefresher", _FakeRefresher)
    monkeypatch.setattr(
        app_fast,
        "_refresh_market_data_for_gui",
        lambda source=None, rebuild_shortlist=True, **kwargs: {
            "source": source,
            "rebuild_shortlist": rebuild_shortlist,
            "refreshed": 2,
            "failed": 0,
        },
    )

    response = client.get(
        "/api/query/run?dataset=signal_scan&source=sweden&signal=trend_weakening"
        "&min_reliability=6.5&signal_age_max=2&refresh_if_needed=true"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["dataset"] == "signal_scan"
    assert data["rows"][0]["ticker"] == "XACT.ST"
    assert data["refresh"]["requested"] is True
    assert data["refresh"]["result"]["refreshed"] == 2
    assert data["refresh"]["result"]["rebuild_shortlist"] is False


def test_api_status():
    """Verify the root endpoint loads."""
    response = client.get("/")
    assert response.status_code == 200


def test_screen_endpoint(monkeypatch):
    """Verify the screen endpoint preserves its response contract."""
    monkeypatch.setattr(
        app_fast,
        "screen_with_controls",
        lambda **_kwargs: {
            "matches": [{"ticker": "AAA.ST", "close": 100.0}],
            "errors": [],
            "total_errors": 0,
            "total_candidates": 1,
            "filters": {},
        },
    )
    response = client.get("/api/screen")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, dict)
    assert "matches" in data
    assert isinstance(data["matches"], list)
    if len(data["matches"]) > 0:
        assert "ticker" in data["matches"][0]
        assert "close" in data["matches"][0]


def test_screen_endpoint_refreshes_on_gui_request(monkeypatch):
    captured = {"called": False}

    def fake_refresh(source=None, **kwargs):
        captured["called"] = True
        captured["source"] = source
        return {"refreshed": 1}

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._refresh_market_data_for_gui",
        fake_refresh,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.screen_with_controls",
        lambda **_kwargs: {
            "matches": [],
            "errors": [],
            "total_errors": 0,
            "total_candidates": 0,
            "filters": {},
        },
    )

    response = client.get("/api/screen?refresh=true")
    assert response.status_code == 200
    assert captured["called"] is True
    assert captured["source"] is None


def test_screen_presets_endpoint_returns_defaults():
    response = client.get("/api/screen/presets")

    assert response.status_code == 200
    data = response.json()
    assert data["schema_version"] == "screen_presets_v1"
    assert "default_filters" in data
    assert data["default_filters"]["lookback_days"] == 30
    assert data["default_filters"]["timeline_order"] == [
        "rsi",
        "macd",
        "stoch",
        "supertrend",
        "ema_relationship",
    ]
    assert isinstance(data["presets"], list)


def test_continuous_matches_endpoint_reads_csv_without_running_work(
    monkeypatch, tmp_path
):
    from ETF_screener.continuous_runner import (
        CSV_SCHEMA_VERSION,
        DSLXJob,
        RunnerConfig,
        publish_match_csv,
    )

    csv_path = tmp_path / "latest.csv"
    status_path = tmp_path / "status.json"
    config = RunnerConfig(
        path=tmp_path / "config.json",
        enabled=True,
        cycle_interval_seconds=3600,
        retry_initial_seconds=60,
        retry_max_seconds=900,
        universes=("nasdaq",),
        refresh={},
        jobs=(
            DSLXJob(
                "compression",
                Path("strategies/dslx/ha_compression_breakout.dslx").resolve(),
                "nasdaq",
            ),
        ),
        matches_csv=csv_path,
        status_json=status_path,
        results_dir=tmp_path / "history",
        history_limit=2,
        lock_file=tmp_path / "runner.lock",
    )
    publish_match_csv(
        csv_path,
        [
            {
                "schema_version": CSV_SCHEMA_VERSION,
                "entry_date": "2026-09-25",
                "ticker": "AAA",
                "name": "Alpha",
                "strategy": "ha_compression_breakout",
                "job_name": "compression",
                "scan_scope": "nasdaq",
                "entry_price": 12.5,
                "signal_age": 0,
                "scan_time": pd.Timestamp.now(tz="UTC").isoformat(),
                "required_market_date": "2026-09-25",
                "status": "Entry Signal",
                "open": 12,
                "high": 13,
                "low": 11,
                "close": 12.5,
                "volume": 1000,
                "rsi": 55,
                "candles_json": '[{"name":"breakout"}]',
            }
        ],
    )
    status_path.write_text(json.dumps({"phase": "idle"}), encoding="utf-8")
    monkeypatch.setattr(app_fast, "load_runner_config", lambda _path: config)
    monkeypatch.setattr(
        app_fast,
        "MarketDataRefresher",
        lambda *_args, **_kwargs: pytest.fail("CSV read must not refresh"),
    )
    monkeypatch.setattr(
        app_fast,
        "DSLXProgramInterpreter",
        lambda *_args, **_kwargs: pytest.fail("CSV read must not run DSLX"),
    )
    app_fast._load_continuous_match_csv.cache_clear()

    response = client.get("/api/continuous-matches?scan_scope=nasdaq")

    assert response.status_code == 200
    payload = response.json()
    assert payload["state"] == "current"
    assert payload["is_stale"] is False
    assert payload["entry_date"] == "2026-09-25"
    assert payload["matches"][0]["ticker"] == "AAA"
    assert payload["matches"][0]["candles"] == [{"name": "breakout"}]


def test_continuous_matches_endpoint_reports_missing_and_malformed(
    monkeypatch, tmp_path
):
    from ETF_screener.continuous_runner import DSLXJob, RunnerConfig

    config = RunnerConfig(
        path=tmp_path / "config.json",
        enabled=True,
        cycle_interval_seconds=3600,
        retry_initial_seconds=60,
        retry_max_seconds=900,
        universes=("nasdaq",),
        refresh={},
        jobs=(DSLXJob("simple", Path("strategies/dslx/simple_green.dslx"), "nasdaq"),),
        matches_csv=tmp_path / "missing.csv",
        status_json=tmp_path / "status.json",
        results_dir=tmp_path / "history",
        history_limit=2,
        lock_file=tmp_path / "runner.lock",
    )
    monkeypatch.setattr(app_fast, "load_runner_config", lambda _path: config)

    missing = client.get("/api/continuous-matches")
    assert missing.status_code == 200
    assert missing.json()["state"] == "unavailable"

    config.matches_csv.write_text("wrong,column\n1,2\n", encoding="utf-8")
    app_fast._load_continuous_match_csv.cache_clear()
    malformed = client.get("/api/continuous-matches")
    assert malformed.status_code == 503
    assert malformed.json()["state"] == "malformed"


def test_continuous_matches_empty_successful_snapshot_is_fresh(monkeypatch, tmp_path):
    from ETF_screener.continuous_runner import DSLXJob, RunnerConfig, publish_match_csv

    config = RunnerConfig(
        path=tmp_path / "config.json",
        enabled=True,
        cycle_interval_seconds=3600,
        retry_initial_seconds=60,
        retry_max_seconds=900,
        universes=("nasdaq",),
        refresh={},
        jobs=(DSLXJob("simple", Path("strategies/dslx/simple_green.dslx"), "nasdaq"),),
        matches_csv=tmp_path / "latest.csv",
        status_json=tmp_path / "status.json",
        results_dir=tmp_path / "history",
        history_limit=2,
        lock_file=tmp_path / "runner.lock",
    )
    publish_match_csv(config.matches_csv, [])
    completed = pd.Timestamp.now(tz="UTC").isoformat()
    config.status_json.write_text(
        json.dumps({"phase": "idle", "last_successful_cycle": completed}),
        encoding="utf-8",
    )
    monkeypatch.setattr(app_fast, "load_runner_config", lambda _path: config)
    app_fast._load_continuous_match_csv.cache_clear()

    response = client.get("/api/continuous-matches")

    assert response.status_code == 200
    assert response.json()["state"] == "empty"
    assert response.json()["is_stale"] is False
    assert response.json()["scan_time"] == completed


def test_continuous_matches_rejects_invalid_typed_row(monkeypatch, tmp_path):
    from ETF_screener.continuous_runner import DSLXJob, RunnerConfig

    config = RunnerConfig(
        path=tmp_path / "config.json",
        enabled=True,
        cycle_interval_seconds=3600,
        retry_initial_seconds=60,
        retry_max_seconds=900,
        universes=("nasdaq",),
        refresh={},
        jobs=(DSLXJob("simple", Path("strategies/dslx/simple_green.dslx"), "nasdaq"),),
        matches_csv=tmp_path / "latest.csv",
        status_json=tmp_path / "status.json",
        results_dir=tmp_path / "history",
        history_limit=2,
        lock_file=tmp_path / "runner.lock",
    )
    fields = list(app_fast.CONTINUOUS_MATCH_COLUMNS)
    row = {field: "" for field in fields}
    row.update(
        schema_version=app_fast.CONTINUOUS_MATCH_SCHEMA_VERSION,
        entry_date="2026-09-25",
        ticker="AAA",
        strategy="simple",
        job_name="simple",
        scan_scope="nasdaq",
        signal_age="not-a-number",
        candles_json="[]",
    )
    pd.DataFrame([row], columns=fields).to_csv(config.matches_csv, index=False)
    monkeypatch.setattr(app_fast, "load_runner_config", lambda _path: config)
    app_fast._load_continuous_match_csv.cache_clear()

    response = client.get("/api/continuous-matches")

    assert response.status_code == 503
    assert response.json()["state"] == "malformed"
    assert "signal_age" in response.json()["detail"]


def test_screen_endpoint_uses_control_screening_when_no_strategy(monkeypatch, tmp_path):
    monkeypatch.setattr(app_fast, "_latest_market_date_for", lambda _db: "2026-07-08")
    monkeypatch.setattr(
        app_fast, "_cached_screen_universe", lambda *_args: ("AAA.DE", "BBB.ST")
    )
    monkeypatch.setattr(
        app_fast,
        "filter_tickers_by_exchange_and_list",
        lambda tickers, **_kwargs: list(tickers),
    )
    captured = {}

    def fake_screen_with_controls(**kwargs):
        captured.update(kwargs)
        return {
            "matches": [
                {
                    "ticker": "AAA.DE",
                    "name": "Alpha ETF",
                    "close": 101.2,
                    "recent_avg_volume": 550000.0,
                    "rsi": 54.2,
                    "macd_cross_days_ago": 8,
                    "rsi_cross_days_ago": 20,
                    "stoch_cross_days_ago": 3,
                    "event_sequence": "RSI -> MACD -> StochRSI",
                    "score": 312.4,
                }
            ],
            "errors": [],
            "total_errors": 0,
            "total_candidates": 1,
            "filters": kwargs["filters"],
        }

    monkeypatch.setattr(app_fast, "screen_with_controls", fake_screen_with_controls)
    monkeypatch.setattr(
        app_fast, "_screen_cache_dir", lambda: tmp_path / "control_screen_cache"
    )

    response = client.get(
        "/api/screen",
        params={
            "scan_scope": "sweden",
            "volume_min": "150000",
            "volume_max": "1200000",
            "macd_event_enabled": "false",
            "rsi_event_enabled": "true",
            "stoch_event_enabled": "false",
            "rsi_cross_value": "30",
            "rsi_cross_mode": "cross_down",
            "stoch_cross_value": "25",
            "stoch_cross_mode": "cross_up",
            "macd_cross_mode": "high_cross_sell",
            "macd_event_age": "40",
            "rsi_event_age": "80",
            "stoch_event_age": "10",
            "preset_name": "Sequence Alpha",
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["preset_name"] == "Sequence Alpha"
    assert data["strategy_name"] == "Sequence Alpha"
    assert data["matches"][0]["ticker"] == "AAA.DE"
    assert data["matches"][0]["strategy"] == "Sequence Alpha"
    assert captured["tickers"] == ["AAA.DE", "BBB.ST"]
    assert captured["filters"]["volume_range"] == {"min": 150000.0, "max": 1200000.0}
    assert captured["filters"]["macd_event_enabled"] is False
    assert captured["filters"]["rsi_event_enabled"] is True
    assert captured["filters"]["stoch_event_enabled"] is False
    assert captured["filters"]["rsi_cross_value"] == 30.0
    assert captured["filters"]["rsi_cross_mode"] == "cross_down"
    assert captured["filters"]["stoch_cross_value"] == 25.0
    assert captured["filters"]["stoch_cross_mode"] == "cross_up"
    assert captured["filters"]["macd_cross_mode"] == "high_cross_sell"
    assert captured["filters"]["macd_event_age"] == 30
    assert captured["filters"]["rsi_event_age"] == 30
    assert captured["filters"]["stoch_event_age"] == 10


def test_screen_endpoint_applies_dslx_named_liquidity_universe(monkeypatch):
    liquid = _make_fake_ohlcv("LIQ.DE", n=30).assign(Volume=20_000.0)
    thin = _make_fake_ohlcv("THIN.DE", n=30).assign(Volume=100.0)

    class _FakeDb:
        db_path = "fake.db"

        def get_etf_data(self, ticker):
            return {"LIQ.DE": liquid, "THIN.DE": thin}[ticker]

    monkeypatch.setattr(app_fast, "get_db", lambda: _FakeDb())
    monkeypatch.setattr(app_fast, "_latest_market_date_for", lambda _db: "2026-07-08")
    monkeypatch.setattr(
        app_fast, "_cached_screen_universe", lambda *_args: ("LIQ.DE", "THIN.DE")
    )
    monkeypatch.setattr(
        app_fast,
        "filter_tickers_by_exchange_and_list",
        lambda tickers, **_kwargs: list(tickers),
    )
    monkeypatch.setattr(app_fast, "_cached_etf_metadata_map", lambda: {})

    response = client.get(
        "/api/screen",
        params={
            "request_id": "dslx-live-events",
            "dsl_content": """
                universe xetra_liquid {
                  from universe.xetra
                  require liquidity { avg_turnover(20) >= 1000000 active_sessions(20) >= 15 }
                }
                strategy eligible {
                  source universe.xetra_liquid
                  scan latest
                  candle eligible_candle { when => close > 0 }
                  entrystruct { eligible_candle }
                  exitstruct { pass }
                }
                let matches = eligible.run()
                matches.show()
            """,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert [item["ticker"] for item in payload["matches"]] == ["LIQ.DE"]
    assert payload["universe_counts"] == {
        "catalogue_symbols": 2,
        "host_eligible_symbols": 2,
        "symbols_with_usable_data": 2,
        "stale_symbols_rejected": 0,
        "required_market_date": None,
        "dslx_liquidity_rejected": 1,
        "strategy_evaluated": 1,
    }
    events = client.get(
        "/api/screen/events",
        params={"run_id": "dslx-live-events"},
    ).json()["events"]
    live_matches = [
        event["payload"]["match"] for event in events if event["type"] == "match"
    ]
    assert [item["ticker"] for item in live_matches] == ["LIQ.DE"]


def test_structural_dslx_screen_reuses_cached_result(monkeypatch, tmp_path):
    frame = _make_fake_ohlcv("AAA", n=30)
    frame["Open"] = frame["Close"] - 1.0
    calls = []

    class _FakeDb:
        db_path = "fake.db"

        def get_etf_data(self, ticker):
            calls.append(ticker)
            return frame

    cache_dir = tmp_path / "screen-cache"
    cache_dir.mkdir()
    monkeypatch.setattr(app_fast, "get_db", lambda: _FakeDb())
    monkeypatch.setattr(app_fast, "_latest_market_date_for", lambda _db: "2026-09-04")
    monkeypatch.setattr(app_fast, "_cached_screen_universe", lambda *_args: ("AAA",))
    monkeypatch.setattr(
        app_fast,
        "filter_tickers_by_exchange_and_list",
        lambda tickers, **_kwargs: list(tickers),
    )
    monkeypatch.setattr(app_fast, "_cached_etf_metadata_map", lambda: {})
    monkeypatch.setattr(app_fast, "_screen_cache_dir", lambda: cache_dir)
    app_fast._load_cached_screen_result.cache_clear()
    source = """
      strategy cached {
        candle green { when => is_green }
        entrystruct { green }
        exitstruct { pass }
      }
      let matches = cached.run()
      matches.show()
    """

    first = client.get(
        "/api/screen",
        params={"request_id": "structural-cache-1", "dsl_content": source},
    )
    second = client.get(
        "/api/screen",
        params={"request_id": "structural-cache-2", "dsl_content": source},
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json() == first.json()
    assert calls == ["AAA"]


def test_structural_dslx_screen_does_not_apply_focused_nasdaq_gate(
    monkeypatch, tmp_path
):
    frame = _make_fake_ohlcv("FOCUS", n=30)
    frame["Date"] = pd.bdate_range(end="2026-09-04", periods=len(frame))
    loaded = []

    class _FakeDb:
        db_path = "fake.db"

        def get_etf_data(self, ticker):
            loaded.append(ticker)
            return frame

    cache_dir = tmp_path / "screen-cache"
    cache_dir.mkdir()
    monkeypatch.setattr(app_fast, "get_db", lambda: _FakeDb())
    monkeypatch.setattr(app_fast, "_latest_market_date_for", lambda _db: "2026-09-04")
    monkeypatch.setattr(
        app_fast, "_cached_screen_universe", lambda *_args: ("FOCUS", "OUTSIDE")
    )
    monkeypatch.setattr(
        app_fast,
        "_load_metadata_file_map",
        lambda path: (
            {"FOCUS": {"name": "Focus"}, "OUTSIDE": {"name": "Outside"}}
            if path == app_fast.NASDAQ_METADATA_PATH
            else {}
        ),
    )
    monkeypatch.setattr(
        app_fast,
        "filter_tickers_by_exchange_and_list",
        lambda tickers, **_kwargs: list(tickers),
    )
    monkeypatch.setattr(
        app_fast,
        "filter_low_vitality_nasdaq_tickers",
        lambda **_kwargs: pytest.fail("DSLX must own Nasdaq liquidity filtering"),
    )
    monkeypatch.setattr(app_fast, "_cached_etf_metadata_map", lambda: {})
    monkeypatch.setattr(app_fast, "_screen_cache_dir", lambda: cache_dir)
    app_fast._load_cached_screen_result.cache_clear()
    source = """
      strategy focused {
        candle positive { when => close > 0 }
        entrystruct { positive }
        exitstruct { pass }
      }
      let matches = focused.run()
      matches.show()
    """

    response = client.get(
        "/api/screen",
        params={
            "request_id": "focused-nasdaq",
            "scan_scope": "nasdaq",
            "dsl_content": source,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total_candidates"] == 2
    assert [item["ticker"] for item in payload["matches"]] == ["FOCUS", "OUTSIDE"]
    assert payload["universe_counts"] == {
        "catalogue_symbols": 2,
        "host_eligible_symbols": 2,
        "symbols_with_usable_data": 2,
        "stale_symbols_rejected": 0,
        "required_market_date": "2026-09-04",
        "dslx_liquidity_rejected": 0,
        "strategy_evaluated": 2,
    }
    assert loaded == ["FOCUS", "OUTSIDE"]


def test_structural_nasdaq_dslx_rejects_stale_symbol_before_scan(monkeypatch, tmp_path):
    fresh = _make_fake_ohlcv("FRESH", n=30)
    fresh["Date"] = pd.bdate_range(end="2026-09-24", periods=len(fresh))
    stale = _make_fake_ohlcv("STALE", n=30)
    stale["Date"] = pd.bdate_range(end="2026-09-22", periods=len(stale))

    class _FakeDb:
        db_path = "fake.db"

        def get_etf_data(self, ticker):
            return {"FRESH": fresh, "STALE": stale}[ticker]

    cache_dir = tmp_path / "screen-cache"
    cache_dir.mkdir()
    monkeypatch.setattr(app_fast, "get_db", lambda: _FakeDb())
    monkeypatch.setattr(app_fast, "_latest_market_date_for", lambda _db: "2026-09-24")
    monkeypatch.setattr(
        app_fast,
        "_load_metadata_file_map",
        lambda path: (
            {"FRESH": {"name": "Fresh"}, "STALE": {"name": "Stale"}}
            if path == app_fast.NASDAQ_METADATA_PATH
            else {}
        ),
    )
    monkeypatch.setattr(
        app_fast,
        "filter_tickers_by_exchange_and_list",
        lambda tickers, **_kwargs: list(tickers),
    )
    monkeypatch.setattr(app_fast, "_cached_etf_metadata_map", lambda: {})
    monkeypatch.setattr(app_fast, "_screen_cache_dir", lambda: cache_dir)
    app_fast._load_cached_screen_result.cache_clear()
    source = """
      strategy fresh_only {
        scan within 3 candles
        candle positive { when => close > 0 }
        entrystruct { positive }
        exitstruct { pass }
      }
      let matches = fresh_only.run()
      matches.show()
    """

    response = client.get(
        "/api/screen",
        params={
            "request_id": "fresh-nasdaq-only",
            "scan_scope": "nasdaq",
            "dsl_content": source,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert {item["ticker"] for item in payload["matches"]} == {"FRESH"}
    assert payload["universe_counts"] == {
        "catalogue_symbols": 2,
        "host_eligible_symbols": 2,
        "symbols_with_usable_data": 1,
        "stale_symbols_rejected": 1,
        "required_market_date": "2026-09-24",
        "dslx_liquidity_rejected": 0,
        "strategy_evaluated": 1,
    }


def test_screen_reports_dslx_validation_errors_without_a_generic_server_error():
    response = client.get(
        "/api/screen",
        params={
            "scan_scope": "sweden",
            "dsl_content": "strategy old { entry when candle => candle.is_green }",
        },
    )

    assert response.status_code == 422
    assert "no longer supported" in response.json()["detail"]


def test_dashboard_cancel_endpoint_signals_matching_job_token():
    request_id, cancel_event = app_fast._begin_cancellable_job(
        "screen", "screen-cancel-test"
    )
    try:
        response = client.post(
            "/api/jobs/screen/cancel",
            json={"request_id": request_id},
        )
        assert response.status_code == 200
        assert response.json()["cancel_requested"] is True
        assert cancel_event.is_set()
    finally:
        app_fast._finish_cancellable_job("screen", request_id)


def test_dashboard_cancel_endpoint_does_not_cancel_a_newer_job():
    request_id, cancel_event = app_fast._begin_cancellable_job(
        "screen", "current-screen"
    )
    try:
        response = client.post(
            "/api/jobs/screen/cancel",
            json={"request_id": "stale-screen"},
        )
        assert response.status_code == 200
        assert response.json()["cancel_requested"] is False
        assert not cancel_event.is_set()
    finally:
        app_fast._finish_cancellable_job("screen", request_id)


def test_stop_request_interrupts_server_side_dslx_loading(monkeypatch):
    started = threading.Event()
    calls = []
    frame = _make_fake_ohlcv("AAA", n=30)

    class _SlowDb:
        db_path = "fake.db"

        def get_etf_data(self, ticker):
            calls.append(ticker)
            started.set()
            time.sleep(0.01)
            return frame

    tickers = tuple(f"TICKER{index}" for index in range(200))
    monkeypatch.setattr(app_fast, "get_db", lambda: _SlowDb())
    monkeypatch.setattr(app_fast, "_latest_market_date_for", lambda _db: "2026-08-31")
    monkeypatch.setattr(app_fast, "_cached_screen_universe", lambda *_args: tickers)
    monkeypatch.setattr(
        app_fast,
        "filter_tickers_by_exchange_and_list",
        lambda values, **_kwargs: list(values),
    )
    monkeypatch.setattr(app_fast, "_cached_etf_metadata_map", lambda: {})
    source = """
      strategy cancellable {
        candle green { when => is_green }
        entrystruct { green }
        exitstruct { pass }
      }
      let matches = cancellable.run()
      matches.show()
    """
    response_holder = {}

    def run_screen_request():
        response_holder["response"] = client.get(
            "/api/screen",
            params={"request_id": "live-cancel-test", "dsl_content": source},
        )

    worker = threading.Thread(target=run_screen_request)
    worker.start()
    assert started.wait(timeout=2.0)
    cancel_response = client.post(
        "/api/jobs/screen/cancel",
        json={"request_id": "live-cancel-test"},
    )
    worker.join(timeout=2.0)

    assert cancel_response.status_code == 200
    assert cancel_response.json()["cancel_requested"] is True
    assert not worker.is_alive()
    assert response_holder["response"].status_code == 409
    assert response_holder["response"].json()["cancelled"] is True
    assert len(calls) < len(tickers)


def test_dslx_match_event_is_visible_before_screen_finishes(monkeypatch):
    frame = _make_fake_ohlcv("AAA", n=30)
    frame["Open"] = frame["Close"] - 1.0

    class _SlowDb:
        db_path = "fake.db"

        def get_etf_data(self, _ticker):
            time.sleep(0.03)
            return frame

    tickers = tuple(f"LIVE{index}" for index in range(20))
    monkeypatch.setattr(app_fast, "get_db", lambda: _SlowDb())
    monkeypatch.setattr(app_fast, "_latest_market_date_for", lambda _db: "2026-08-31")
    monkeypatch.setattr(app_fast, "_cached_screen_universe", lambda *_args: tickers)
    monkeypatch.setattr(
        app_fast,
        "filter_tickers_by_exchange_and_list",
        lambda values, **_kwargs: list(values),
    )
    monkeypatch.setattr(app_fast, "_cached_etf_metadata_map", lambda: {})
    source = """
      strategy live {
        candle green { when => is_green }
        entrystruct { green }
        exitstruct { pass }
      }
      let matches = live.run()
      matches.show()
    """
    response_holder = {}

    def run_screen_request():
        response_holder["response"] = client.get(
            "/api/screen",
            params={"request_id": "stream-before-done", "dsl_content": source},
        )

    worker = threading.Thread(target=run_screen_request)
    worker.start()
    live_events = []
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not live_events:
        snapshot = client.get(
            "/api/screen/events",
            params={"run_id": "stream-before-done"},
        ).json()
        live_events = [
            event for event in snapshot["events"] if event["type"] == "match"
        ]
        if not live_events:
            time.sleep(0.01)

    assert live_events
    assert worker.is_alive()
    client.post(
        "/api/jobs/screen/cancel",
        json={"request_id": "stream-before-done"},
    )
    worker.join(timeout=2.0)
    assert not worker.is_alive()


def test_dslx_worker_uses_its_own_sqlite_connection(monkeypatch, tmp_path):
    db_path = tmp_path / "thread-affine.db"
    frame = _make_fake_ohlcv("THREAD", n=30)
    frame["Open"] = frame["Close"] - 1.0
    seed_db = app_fast.ETFDatabase(db_path=str(db_path))
    seed_db.insert_dataframe(frame, "THREAD")
    seed_db.close()

    monkeypatch.setattr(
        app_fast,
        "get_db",
        lambda: app_fast.ETFDatabase(db_path=str(db_path)),
    )
    monkeypatch.setattr(app_fast, "_cached_screen_universe", lambda *_args: ("THREAD",))
    monkeypatch.setattr(
        app_fast,
        "filter_tickers_by_exchange_and_list",
        lambda values, **_kwargs: list(values),
    )
    monkeypatch.setattr(app_fast, "_cached_etf_metadata_map", lambda: {})
    source = """
      strategy thread_safe {
        candle green { when => is_green }
        entrystruct { green }
        exitstruct { pass }
      }
      let matches = thread_safe.run()
      matches.show()
    """

    response = client.get(
        "/api/screen",
        params={"request_id": "sqlite-thread-owner", "dsl_content": source},
    )

    assert response.status_code == 200
    assert [item["ticker"] for item in response.json()["matches"]] == ["THREAD"]


def test_dslx_editor_lists_and_loads_file_backed_scripts():
    listing = client.get("/api/dslx-strategies")

    assert listing.status_code == 200
    strategy_names = set(listing.json())
    assert {
        "simple_green",
        "ha_breakout",
        "ha_compression_breakout",
        "ha_compression_breakout_headroom",
        "ha_continuation_15_in_30",
        "ha_continuation_15_in_30_recent",
        "ha_red_to_green",
        "ha_trend_continuation",
        "ha_trend_continuation2",
        "ha_trend_continuation_tightened",
    }.issubset(strategy_names)
    assert set(client.get("/api/strategies").json()) == strategy_names

    script = client.get("/api/dslx-strategy/simple_green")

    assert script.status_code == 200
    assert "entrystruct" in script.json()["content"]
    assert "exitstruct { pass }" in script.json()["content"]
    assert (
        client.get("/api/strategy/simple_green").json()["content"]
        == script.json()["content"]
    )

    archived_duplicate = client.get(
        "/api/dslx-strategy/ha_breakout_liquid_filtered_struct"
    )
    assert archived_duplicate.status_code == 404
    assert "ha_breakout_liquid_filtered_struct" not in strategy_names

    archived_dipfinder = client.get("/api/dslx-strategy/ha_dipfinder")
    assert archived_dipfinder.status_code == 404
    assert "ha_dipfinder" not in strategy_names

    for archived_name in {
        "ha_breakout_average",
        "ha_breakout_early_days",
        "ha_breakout_liquid_filtered",
        "ha_breakout_loose",
        "ha_breakout_strict",
        "ha_three_strong_men",
    }:
        assert client.get(f"/api/dslx-strategy/{archived_name}").status_code == 404
        assert archived_name not in strategy_names


def test_dslx_catalogue_discovers_new_file_without_backend_restart(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(app_fast, "DSLX_STRATEGY_DIRECTORY", tmp_path)

    assert client.get("/api/dslx-strategies").json() == []
    (tmp_path / "just_added.dslx").write_text(
        """
        strategy just_added {
          candle green { when => is_green }
          entrystruct { green }
          exitstruct { pass }
        }
        let matches = just_added.run()
        matches.show()
        """,
        encoding="utf-8",
    )

    assert client.get("/api/dslx-strategies").json() == ["just_added"]
    loaded = client.get("/api/dslx-strategy/just_added")
    assert loaded.status_code == 200
    assert loaded.json()["name"] == "just_added"


def test_dslx_editor_logs_validation_details(monkeypatch, tmp_path, caplog):
    path = tmp_path / "invalid.dslx"
    path.write_text(
        "strategy invalid { candle nope { when => true } }", encoding="utf-8"
    )
    monkeypatch.setattr(app_fast, "_dslx_strategy_path", lambda _name: path)

    with caplog.at_level(logging.WARNING):
        response = client.get("/api/dslx-strategy/invalid")

    assert response.status_code == 422
    assert "invalid.dslx" in caplog.text
    assert "needs an entrystruct" in caplog.text


def test_dslx_editor_saves_only_a_valid_complete_script(monkeypatch, tmp_path):
    monkeypatch.setattr(
        app_fast, "_dslx_strategy_path", lambda name: tmp_path / f"{name}.dslx"
    )
    content = """
        strategy saved {
          candle green { when => is_green }
          entrystruct { green }
          exitstruct { pass }
        }
        let matches = saved.run()
        matches.show()
    """

    response = client.post(
        "/api/dslx-strategy/save", json={"name": "saved", "content": content}
    )

    assert response.status_code == 200
    assert (tmp_path / "saved.dslx").read_text(encoding="utf-8").endswith("\n")

    invalid = client.post(
        "/api/dslx-strategy/save",
        json={
            "name": "incomplete",
            "content": "strategy x { candle green { when => true } }",
        },
    )

    assert invalid.status_code == 422


def test_screen_with_controls_reuses_indicator_history_cache(monkeypatch, tmp_path):
    screener_controls.clear_indicator_history_cache()
    monkeypatch.setattr(
        screener_controls,
        "INDICATOR_HISTORY_DISK_CACHE",
        str(tmp_path / "indicator-history-cache"),
    )
    call_counts = {
        "load": 0,
        "rsi": 0,
        "macd": 0,
        "stoch": 0,
    }

    dates = pd.date_range(end="2026-07-06", periods=80, freq="B")
    closes = pd.Series(np.linspace(100.0, 120.0, len(dates)))
    volumes = pd.Series(np.full(len(dates), 500_000.0))

    def fake_load_recent_price_history(*_args, **_kwargs):
        call_counts["load"] += 1
        return pd.DataFrame(
            {
                "ticker": ["AAA.DE"] * len(dates),
                "date": dates,
                "close": closes,
                "volume": volumes,
            }
        )

    def fake_calculate_rsi(close, period=14):
        call_counts["rsi"] += 1
        return pd.Series(np.linspace(40.0, 60.0, len(close)))

    def fake_calculate_macd(close):
        call_counts["macd"] += 1
        base = pd.Series(np.linspace(-1.0, 1.0, len(close)))
        return base, base.shift(1).fillna(base.iloc[0]), pd.Series(np.zeros(len(close)))

    def fake_calculate_stoch_rsi(close, **_kwargs):
        call_counts["stoch"] += 1
        base = pd.Series(np.linspace(20.0, 80.0, len(close)))
        return base, base

    monkeypatch.setattr(
        screener_controls,
        "load_recent_price_history",
        fake_load_recent_price_history,
    )
    monkeypatch.setattr(screener_controls, "calculate_rsi", fake_calculate_rsi)
    monkeypatch.setattr(screener_controls, "calculate_macd", fake_calculate_macd)
    monkeypatch.setattr(
        screener_controls,
        "calculate_stoch_rsi",
        fake_calculate_stoch_rsi,
    )

    base_filters = {
        "lookback_days": 180,
        "volume_range": {"min": 0.0, "max": 20_000_000.0},
        "macd_event_enabled": False,
        "rsi_event_enabled": False,
        "stoch_event_enabled": False,
    }
    first = screener_controls.screen_with_controls(
        db_path="fake.db",
        tickers=["AAA.DE"],
        latest_market_date="2026-07-06",
        filters=base_filters,
    )
    second = screener_controls.screen_with_controls(
        db_path="fake.db",
        tickers=["AAA.DE"],
        latest_market_date="2026-07-06",
        filters={**base_filters, "volume_range": {"min": 100_000.0, "max": 800_000.0}},
    )

    assert len(first["matches"]) == 1
    assert len(second["matches"]) == 1
    assert first["indicator_cache_hit"] is False
    assert second["indicator_cache_hit"] is True
    assert call_counts == {
        "load": 1,
        "rsi": 1,
        "macd": 1,
        "stoch": 1,
    }


def test_indicator_history_cache_key_changes_when_database_changes(tmp_path):
    db_path = tmp_path / "etfs.db"
    db_path.write_bytes(b"initial")
    first = screener_controls._indicator_history_cache_key(
        str(db_path),
        ["AAA.DE"],
        latest_market_date="2026-08-12",
        history_days=365,
    )

    changed_mtime_ns = db_path.stat().st_mtime_ns + 1_000_000
    db_path.write_bytes(b"refreshed")
    os.utime(db_path, ns=(changed_mtime_ns, changed_mtime_ns))
    second = screener_controls._indicator_history_cache_key(
        str(db_path),
        ["AAA.DE"],
        latest_market_date="2026-08-12",
        history_days=365,
    )

    assert first != second


def test_cached_screen_universe_uses_db_backed_tickers_only(monkeypatch):
    app_fast._cached_screen_universe.cache_clear()

    class FakeDb:
        def _get_connection(self):
            return object()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, _tb):
            return False

    def fake_read_sql_query(query, conn):
        return pd.DataFrame({"ticker": ["AAA.DE", "BBB.DE", "CCC.ST"]})

    def fail_if_metadata_loaded():
        raise AssertionError("screen universe should not depend on metadata keys")

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.ETFDatabase", lambda db_path=None: FakeDb()
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.pd.read_sql_query", fake_read_sql_query
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_blacklist_tickers", lambda: {"BBB.DE"}
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_etf_metadata_map",
        fail_if_metadata_loaded,
    )

    result = app_fast._cached_screen_universe("fake-db", "2026-04-01")

    assert result == ("AAA.DE", "CCC.ST")


def test_cached_screen_universe_checks_zero_volume_only_in_latest_30_rows(
    monkeypatch, tmp_path
):
    db_path = tmp_path / "screen-universe.db"
    dates = pd.date_range(end="2026-09-01", periods=60, freq="D")

    def frame_with_volumes(volumes):
        return pd.DataFrame(
            {
                "Date": dates,
                "Open": [100.0] * 60,
                "High": [101.0] * 60,
                "Low": [99.0] * 60,
                "Close": [100.5] * 60,
                "Volume": volumes,
            }
        )

    with ETFDatabase(db_path=str(db_path)) as database:
        database.insert_dataframe(
            frame_with_volumes([0.0] * 2 + [1_000.0] * 58), "OLDZERO"
        )
        database.insert_dataframe(
            frame_with_volumes([1_000.0] * 58 + [0.0] * 2), "NEWZERO"
        )

    monkeypatch.setattr(app_fast, "_cached_blacklist_tickers", lambda: set())
    app_fast._cached_screen_universe.cache_clear()
    try:
        result = app_fast._cached_screen_universe(str(db_path), "2026-09-01")
    finally:
        app_fast._cached_screen_universe.cache_clear()

    assert "OLDZERO" in result
    assert "NEWZERO" not in result


def test_screen_endpoint_honors_scan_scope_list(monkeypatch, tmp_path):
    captured = {}
    cache_dir = None

    (tmp_path / "fake-db").touch()

    class FakeDb:
        db_path = str(tmp_path / "fake-db")

        def get_latest_market_date(self):
            return "2026-04-01"

    class FakeBacktester:
        def __init__(self):
            self.db = FakeDb()
            self.db_path = str(tmp_path / "fake-db")
            self.scripted_strategy = lambda *args, **kwargs: None

        def run_parallel_backtest(self, tickers, *args, **kwargs):
            captured["backtest_tickers"] = list(tickers)
            return []

    def fake_get_db():
        return FakeDb()

    def fake_universe(db_path, latest_market_date):
        captured["universe_args"] = (db_path, latest_market_date)
        return ("AAA.DE", "BBB.ST", "CCC.DE")

    def fake_filter(tickers, exchange=None, ticker_list=None, scan_scope=None):
        captured["filter_args"] = {
            "tickers": list(tickers),
            "exchange": exchange,
            "ticker_list": ticker_list,
            "scan_scope": scan_scope,
        }
        return ["BBB.ST"] if scan_scope == "list" else list(tickers)

    def fake_cache_dir():
        nonlocal cache_dir
        if cache_dir is None:
            cache_dir = tmp_path / "screen_requests_scope"
            cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir

    monkeypatch.setattr("ETF_screener.dashboard.app_fast.get_db", fake_get_db)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_screen_universe", fake_universe
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.filter_tickers_by_exchange_and_list",
        fake_filter,
    )
    monkeypatch.setattr("ETF_screener.dashboard.app_fast.Backtester", FakeBacktester)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._screen_cache_dir", fake_cache_dir
    )

    response = client.get(
        "/api/screen?scan_scope=list&ticker_list=BBB.ST&dsl_content=TRIGGER:%20close%20%3E%20ema_50"
    )
    assert response.status_code == 200
    assert captured["filter_args"]["scan_scope"] == "list"
    assert captured["filter_args"]["ticker_list"] == "BBB.ST"
    assert captured["backtest_tickers"] == ["BBB.ST"]


def test_screen_export_endpoint_writes_csv(monkeypatch, tmp_path):
    export_dir = tmp_path / "exports"

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.SCREEN_EXPORTS_DIR", export_dir
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._write_top_matches_csv",
        lambda *args, **kwargs: export_dir / "top_matches_demo.csv",
    )

    response = client.post(
        "/api/screen/export",
        json={
            "strategy_name": "demo",
            "scan_scope": "xetra",
            "matches": [
                {
                    "ticker": "AAA.DE",
                    "status": "Entry Signal",
                    "close": 12.34,
                    "volume": 123456,
                    "return_pct": 4.5,
                    "change_pct": 1.2,
                    "ema_50_slope": 0.33,
                    "days_since_entry": 0,
                    "score": 0.88,
                },
                {
                    "ticker": "BBB.DE",
                    "status": "Recent Entry (2d)",
                    "close": 23.45,
                    "volume": 234567,
                    "return_pct": 6.7,
                    "change_pct": -0.4,
                    "ema_50_slope": 0.21,
                    "days_since_entry": 2,
                    "score": 0.76,
                },
            ],
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment;" in response.headers["content-disposition"]
    exported = pd.read_csv(StringIO(response.text))
    assert exported["ticker"].tolist() == ["AAA.DE", "BBB.DE"]
    assert exported["rank"].tolist() == [1, 2]


def test_build_screen_google_sheet_title_reflects_settings():
    title = build_screen_google_sheet_title(
        strategy_name="Elusive Dip",
        scan_scope="sweden",
        ticker_list="XACT.ST,AZA.ST",
        disqualifiers={
            "exclude_overbought": True,
            "exclude_weak_liquidity": False,
            "exclude_unprofitable": True,
        },
        exported_at=datetime(2026, 6, 17, 14, 35),
    )

    assert title == "screen-sweden-elusive-dip-xob-xnp-260617T1435"


def test_screen_export_google_endpoint_returns_sheet_metadata(monkeypatch):
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._export_top_matches_to_google_drive",
        lambda matches, **kwargs: {
            "spreadsheet_id": "sheet-123",
            "spreadsheet_url": "https://docs.google.com/spreadsheets/d/sheet-123",
            "folder_id": "folder-456",
            "folder_name": "Auto Exports",
            "title": "screen-sweden-demo-base-260617T1435",
            "match_count": len(matches),
        },
    )

    response = client.post(
        "/api/screen/export/google",
        json={
            "strategy_name": "demo",
            "scan_scope": "sweden",
            "disqualifiers": {"exclude_overbought": True},
            "matches": [
                {
                    "ticker": "AAA.ST",
                    "status": "Entry Signal",
                    "close": 12.34,
                    "volume": 123456,
                    "return_pct": 4.5,
                    "change_pct": 1.2,
                    "ema_50_slope": 0.33,
                    "days_since_entry": 0,
                    "score": 0.88,
                }
            ],
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["provider"] == "google_sheets"
    assert data["spreadsheet_id"] == "sheet-123"
    assert data["folder_name"] == "Auto Exports"
    assert data["match_count"] == 1


def test_screen_endpoint_fallback_honors_sweden_scan_scope(monkeypatch, tmp_path):
    captured = {}
    cache_dir = None

    (tmp_path / "fake-db").touch()

    class FakeDb:
        db_path = str(tmp_path / "fake-db")

        def get_latest_market_date(self):
            return "2026-04-01"

        def _get_connection(self):
            return object()

    def fake_get_db():
        return FakeDb()

    def fake_universe(db_path, latest_market_date):
        captured["universe_args"] = (db_path, latest_market_date)
        return ("AAA.DE", "BBB.ST", "CCC.ST")

    def fake_filter(tickers, exchange=None, ticker_list=None, scan_scope=None):
        captured["filter_args"] = {
            "tickers": list(tickers),
            "exchange": exchange,
            "ticker_list": ticker_list,
            "scan_scope": scan_scope,
        }
        return ["BBB.ST", "CCC.ST"] if scan_scope == "sweden" else list(tickers)

    def fake_cache_dir():
        nonlocal cache_dir
        if cache_dir is None:
            cache_dir = tmp_path / "screen_requests_fallback_sweden"
            cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir

    def fake_screen_with_controls(**kwargs):
        captured["screen_kwargs"] = kwargs
        return {
            "matches": [
                {
                    "ticker": "BBB.ST",
                    "name": "BBB.ST",
                    "close": 20.0,
                    "recent_avg_volume": 2000.0,
                    "rsi": 52.0,
                    "score": 100.0,
                },
                {
                    "ticker": "CCC.ST",
                    "name": "CCC.ST",
                    "close": 30.0,
                    "recent_avg_volume": 3000.0,
                    "rsi": 55.0,
                    "score": 98.0,
                },
            ],
            "errors": [],
            "total_errors": 0,
            "total_candidates": 2,
            "filters": kwargs["filters"],
        }

    monkeypatch.setattr("ETF_screener.dashboard.app_fast.get_db", fake_get_db)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_screen_universe", fake_universe
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.filter_tickers_by_exchange_and_list",
        fake_filter,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.screen_with_controls",
        fake_screen_with_controls,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._screen_cache_dir", fake_cache_dir
    )

    response = client.get("/api/screen?scan_scope=sweden")

    assert response.status_code == 200
    data = response.json()
    assert captured["filter_args"]["scan_scope"] == "sweden"
    assert captured["screen_kwargs"]["tickers"] == ["BBB.ST", "CCC.ST"]
    assert [match["ticker"] for match in data["matches"]] == ["BBB.ST", "CCC.ST"]


def test_screen_endpoint_reuses_cached_result(monkeypatch, tmp_path):
    calls = {"run_parallel_backtest": 0}

    (tmp_path / "fake-db").touch()

    class FakeDb:
        db_path = str(tmp_path / "fake-db")

        def get_latest_market_date(self):
            return "2026-04-01"

        def _get_connection(self):
            raise AssertionError("fallback DB connection should not be used here")

    class FakeBacktester:
        def __init__(self, *args, **kwargs):
            self.db_path = str(tmp_path / "fake-db")
            self._db = FakeDb()
            self.scripted_strategy = lambda *args, **kwargs: None

        @property
        def db(self):
            return self._db

        def run_parallel_backtest(self, tickers, *args, **kwargs):
            calls["run_parallel_backtest"] += 1
            df = pd.DataFrame(
                {
                    "close": [9.0, 10.0, 11.0, 12.0, 13.0],
                    "close_d1": [8.0, 9.0, 10.0, 11.0, 12.0],
                    "ema_20": [10.0] * 5,
                    "ema_20_d1": [10.0] * 5,
                    "signal": [0, 0, 1, 0, 0],
                    "exit_condition": [False] * 5,
                }
            )
            return [
                {
                    "ticker": tickers[0],
                    "df": df,
                    "total_return_pct": 2.5,
                    "win_rate_pct": 50.0,
                    "profit_factor": 1.1,
                    "sharpe_ratio": 0.7,
                    "max_drawdown_pct": 1.5,
                    "num_trades": 1,
                }
            ]

    def fake_get_db():
        return FakeDb()

    def fake_universe(db_path, latest_market_date):
        return ("AAA.DE",)

    def fake_filter(tickers, exchange=None, ticker_list=None, scan_scope=None):
        return list(tickers)

    def fake_cache_dir():
        cache_dir = tmp_path / "screen_requests"
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir

    monkeypatch.setattr("ETF_screener.dashboard.app_fast.get_db", fake_get_db)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_screen_universe", fake_universe
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.filter_tickers_by_exchange_and_list",
        fake_filter,
    )
    monkeypatch.setattr("ETF_screener.dashboard.app_fast.Backtester", FakeBacktester)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._screen_cache_dir", fake_cache_dir
    )

    params = "dsl_content=TRIGGER:%20close%20%3E%20ema_20"
    first = client.get(f"/api/screen?{params}")
    second = client.get(f"/api/screen?{params}")

    assert first.status_code == 200
    assert second.status_code == 200
    assert calls["run_parallel_backtest"] == 1
    assert first.json() == second.json()


def test_screen_request_signature_changes_with_disqualifiers():
    base_kwargs = {
        "strategy_name": "demo",
        "strategy_text": "TRIGGER: close > ema_20",
        "latest_market_date": "2026-04-01",
        "scan_scope": "sweden",
        "exchange": None,
        "ticker_list": None,
        "tickers": ["AAA.ST"],
        "fallback_mode": False,
    }

    base_signature = app_fast._screen_request_signature(
        **base_kwargs,
        disqualifiers=app_fast._normalize_screen_disqualifiers(),
    )
    overbought_signature = app_fast._screen_request_signature(
        **base_kwargs,
        disqualifiers=app_fast._normalize_screen_disqualifiers(exclude_overbought=True),
    )

    assert base_signature != overbought_signature


def test_screen_endpoint_disqualifies_matches_when_filters_enabled(
    monkeypatch, tmp_path
):
    (tmp_path / "fake-db").touch()

    class FakeDb:
        db_path = str(tmp_path / "fake-db")

        def get_latest_market_date(self):
            return "2026-04-01"

        def _get_connection(self):
            raise AssertionError("fallback DB connection should not be used here")

    def make_result_df(
        *,
        close: float,
        volume: float,
        rsi: float,
        zero_volume_rows: int = 0,
    ) -> pd.DataFrame:
        volumes = [volume] * 20
        for idx in range(min(max(int(zero_volume_rows), 0), len(volumes))):
            volumes[idx] = 0.0
        closes = [close] * 20
        return pd.DataFrame(
            {
                "close": closes,
                "close_d1": closes,
                "ema_20": [close - 1.0] * 20,
                "ema_20_d1": [close - 1.0] * 20,
                "ema_50_slope": [0.25] * 20,
                "volume": volumes,
                "rsi": [rsi] * 20,
                "signal": [0] * 19 + [1],
                "exit_condition": [False] * 20,
            }
        )

    class FakeBacktester:
        def __init__(self, *args, **kwargs):
            self.db_path = str(tmp_path / "fake-db")
            self._db = FakeDb()
            self.scripted_strategy = lambda *args, **kwargs: None

        @property
        def db(self):
            return self._db

        def run_parallel_backtest(self, tickers, *args, **kwargs):
            result_map = {
                "OVER.ST": make_result_df(close=100.0, volume=150_000.0, rsi=75.0),
                "THIN.ST": make_result_df(
                    close=10.0,
                    volume=1_000.0,
                    rsi=55.0,
                    zero_volume_rows=2,
                ),
                "LOSS.ST": make_result_df(close=50.0, volume=120_000.0, rsi=58.0),
                "KEEP.ST": make_result_df(close=80.0, volume=200_000.0, rsi=54.0),
            }
            return [
                {"ticker": ticker, "df": result_map[ticker], "total_return_pct": 3.5}
                for ticker in tickers
            ]

    def fake_cache_dir():
        cache_dir = tmp_path / "screen_requests_disqualifiers"
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir

    def fake_profitability_snapshot(ticker):
        return {
            "ticker": ticker,
            "quote_type": "EQUITY",
            "is_fund": False,
            "is_profitable": ticker != "LOSS.ST",
        }

    monkeypatch.setattr("ETF_screener.dashboard.app_fast.get_db", lambda: FakeDb())
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_screen_universe",
        lambda db_path, latest_market_date: (
            "OVER.ST",
            "THIN.ST",
            "LOSS.ST",
            "KEEP.ST",
        ),
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.filter_tickers_by_exchange_and_list",
        lambda tickers, exchange=None, ticker_list=None, scan_scope=None: list(tickers),
    )
    monkeypatch.setattr("ETF_screener.dashboard.app_fast.Backtester", FakeBacktester)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._screen_cache_dir", fake_cache_dir
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._ticker_profitability_snapshot",
        fake_profitability_snapshot,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._rank_matches",
        lambda matches: matches,
    )

    response = client.get(
        "/api/screen",
        params={
            "dsl_content": "TRIGGER: close > ema_20",
            "exclude_overbought": "true",
            "exclude_weak_liquidity": "true",
            "exclude_unprofitable": "true",
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert [match["ticker"] for match in data["matches"]] == ["KEEP.ST"]
    assert data["total_candidates"] == 4


def test_backtest_endpoint_honors_scan_scope_list(monkeypatch):
    captured = {}

    def fake_evaluate_strategies(**kwargs):
        captured.update(kwargs)
        return pd.DataFrame()

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies", fake_evaluate_strategies
    )

    response = client.get(
        "/api/backtest?scan_scope=list&ticker_list=BBB.ST&dsl_content=TRIGGER:%20close%20%3E%20ema_50"
    )
    assert response.status_code == 200
    assert captured["scan_scope"] == "list"
    assert captured["ticker_list"] == "BBB.ST"


def test_backtest_endpoint_rejects_entry_only_strategy(monkeypatch):
    def fake_evaluate_strategies(**kwargs):
        raise ValueError("Selected strategy(ies) require an exit criterion: NoExit")

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies", fake_evaluate_strategies
    )

    response = client.get(
        "/api/backtest?dsl_content=TRIGGER:%20close%20%3E%20ema_50&strategy_name=NoExit"
    )

    assert response.status_code == 400
    assert "exit criterion" in response.json()["detail"]


def test_backtest_matrix_returns_race_payload(monkeypatch):
    captured_progress = []

    def fake_evaluate_strategies(**kwargs):
        strategy_name = kwargs["strategy_name"]
        progress_callback = kwargs.get("progress_callback")
        if progress_callback is not None:
            progress_callback(
                {
                    "job": "backtest",
                    "phase": "running",
                    "pct": 50.0,
                    "detail": "1/2 tickers complete",
                    "active": True,
                    "payload": {
                        "completed": 1,
                        "total": 2,
                        "ticker_result": {
                            "ticker": (
                                "AAA.DE" if strategy_name == "ha_breakout" else "BBB.ST"
                            ),
                            "completed": 1,
                            "total": 2,
                            "return_pct": (
                                12.0 if strategy_name == "ha_breakout" else 3.0
                            ),
                            "win_rate_pct": 60.0,
                            "profit_factor": 1.4,
                            "sharpe": 1.1,
                            "max_dd_pct": 4.0,
                            "trades": 2,
                        },
                    },
                }
            )
        if strategy_name == "ha_breakout":
            return pd.DataFrame(
                [
                    {
                        "Ticker": "AAA.DE",
                        "Strategy": strategy_name,
                        "Quality Score": 4.5,
                        "Return (%)": 6.0,
                        "Win Rate (%)": 61.0,
                        "Profit Factor": 1.4,
                        "Sharpe": 1.2,
                        "Max DD (%)": 8.0,
                        "Trades": 5,
                        "Days Since Entry": 4,
                    }
                ]
            )
        return pd.DataFrame(
            [
                {
                    "Ticker": "BBB.ST",
                    "Strategy": strategy_name,
                    "Quality Score": 2.0,
                    "Return (%)": 2.5,
                    "Win Rate (%)": 54.0,
                    "Profit Factor": 1.1,
                    "Sharpe": 0.6,
                    "Max DD (%)": 4.0,
                    "Trades": 3,
                    "Days Since Entry": 7,
                }
            ]
        )

    def fake_set_job_progress(*args, **kwargs):
        captured_progress.append({"args": args, "kwargs": kwargs})

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies", fake_evaluate_strategies
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._set_job_progress", fake_set_job_progress
    )

    response = client.get("/api/backtest/matrix?strategies=ha_breakout,ha_red_to_green")
    assert response.status_code == 200
    data = response.json()

    assert data["source_type"] == "saved_matrix"
    assert data["run_id"]
    assert data["race"]["run_id"] == data["run_id"]
    assert data["summary"]["strategy_count"] == 2
    assert len(data["strategy_summaries"]) == 2
    assert data["strategy_summaries"][0]["strategy"] == "ha_breakout"
    assert data["strategy_summaries"][0]["status"] == "done"
    assert data["strategy_summaries"][0]["progress_pct"] == 100.0
    assert data["race"]["completed"] == 2
    assert len(data["race"]["lanes"]) == 2

    payload_calls = [
        call
        for call in captured_progress
        if call["kwargs"].get("payload")
        and "backtest_race" in call["kwargs"]["payload"]
    ]
    assert payload_calls
    last_payload = payload_calls[-1]["kwargs"]["payload"]["backtest_race"]
    assert last_payload["total"] == 2
    assert len(last_payload["lanes"]) == 2
    assert last_payload["lanes"][0]["strategy"] == "ha_breakout"
    live_payload = next(
        call["kwargs"]["payload"]["backtest_race"]
        for call in payload_calls
        if call["kwargs"]["payload"]["backtest_race"]["lanes"][0].get(
            "completed_tickers"
        )
    )
    assert live_payload["lanes"][0]["completed_tickers"] == 1
    assert live_payload["lanes"][0]["processed_tickers"] == 1
    assert live_payload["lanes"][0]["total_tickers"] == 2
    assert live_payload["lanes"][0]["scored_tickers"] == 1
    assert live_payload["lanes"][0]["no_trade_tickers"] == 0
    assert live_payload["lanes"][0]["error_tickers"] == 0
    assert live_payload["lanes"][0]["last_ticker"] == "AAA.DE"
    assert live_payload["lanes"][0]["return_pct"] == 12.0
    assert live_payload["lanes"][0]["trades"] == 2
    assert live_payload["lanes"][0]["win_rate_pct"] == 60.0
    assert live_payload["lanes"][0]["profit_factor"] == 1.4
    assert live_payload["lanes"][0]["sharpe"] == 1.1
    assert live_payload["lanes"][0]["avg_quality_score"] > 0

    events_response = client.get(f"/api/backtest/events?run_id={data['run_id']}")
    assert events_response.status_code == 200
    events = events_response.json()["events"]
    assert [event["seq"] for event in events] == sorted(
        event["seq"] for event in events
    )
    assert any(event["type"] == "run_started" for event in events)
    assert any(
        event["type"] == "lane_started" and event["lane"] == "ha_breakout"
        for event in events
    )
    ticker_events = [event for event in events if event["type"] == "ticker_done"]
    assert ticker_events
    first_ticker = next(
        event["payload"]
        for event in ticker_events
        if event["payload"].get("strategy") == "ha_breakout"
    )
    assert first_ticker["strategy"] == "ha_breakout"
    assert first_ticker["ticker"] == "AAA.DE"
    assert first_ticker["scored"] is True
    assert first_ticker["no_trade"] is False
    assert first_ticker["cache_hit"] is False
    assert first_ticker["work_key"]
    assert any(event["type"] == "run_done" for event in events)

    after_response = client.get(
        f"/api/backtest/events?run_id={data['run_id']}&after_seq={events[0]['seq']}"
    )
    after_events = after_response.json()["events"]
    assert after_events
    assert all(event["seq"] > events[0]["seq"] for event in after_events)


def test_backtest_matrix_live_race_payload_averages_ticker_metrics(monkeypatch):
    captured_progress = []

    def fake_evaluate_strategies(**kwargs):
        progress_callback = kwargs.get("progress_callback")
        if progress_callback is not None:
            for completed, return_pct, trades in [
                (1, 12.0, 2),
                (2, 99.0, 0),
                (3, 6.0, 4),
            ]:
                progress_callback(
                    {
                        "job": "backtest",
                        "phase": "running",
                        "pct": (100.0 / 3.0) * completed,
                        "detail": f"{completed}/3 tickers complete",
                        "active": completed < 3,
                        "payload": {
                            "completed": completed,
                            "total": 3,
                            "ticker_result": {
                                "ticker": f"AAA{completed}.DE",
                                "completed": completed,
                                "total": 3,
                                "return_pct": return_pct,
                                "win_rate_pct": 60.0,
                                "profit_factor": 1.5,
                                "sharpe": 1.0,
                                "max_dd_pct": 5.0,
                                "trades": trades,
                            },
                        },
                    }
                )
        return pd.DataFrame(
            [
                {
                    "Ticker": "AAA1.DE",
                    "Strategy": kwargs["strategy_name"],
                    "Quality Score": 4.5,
                    "Return (%)": 6.0,
                    "Win Rate (%)": 61.0,
                    "Profit Factor": 1.4,
                    "Sharpe": 1.2,
                    "Max DD (%)": 8.0,
                    "Trades": 5,
                    "Days Since Entry": 4,
                }
            ]
        )

    def fake_set_job_progress(*args, **kwargs):
        captured_progress.append({"args": args, "kwargs": kwargs})

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies", fake_evaluate_strategies
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._set_job_progress", fake_set_job_progress
    )

    response = client.get("/api/backtest/matrix?strategies=ha_breakout")
    assert response.status_code == 200

    payloads = [
        call["kwargs"]["payload"]["backtest_race"]
        for call in captured_progress
        if call["kwargs"].get("payload")
        and "backtest_race" in call["kwargs"]["payload"]
    ]
    live_payload = next(
        payload
        for payload in payloads
        if payload["lanes"][0].get("completed_tickers") == 3
    )
    lane = live_payload["lanes"][0]
    assert lane["completed_tickers"] == 3
    assert lane["processed_tickers"] == 3
    assert lane["total_tickers"] == 3
    assert lane["scored_tickers"] == 2
    assert lane["no_trade_tickers"] == 1
    assert lane["error_tickers"] == 0
    assert lane["return_pct"] == 9.0
    assert lane["trades"] == 6
    assert lane["last_ticker"] == "AAA3.DE"
    assert lane["best_ticker"] == "AAA1.DE"
    assert lane["best_return_pct"] == 12.0
    assert lane["avg_quality_score"] > 0


def test_backtest_matrix_emits_cached_lane_event(monkeypatch):
    captured_progress = []

    def fake_evaluate_strategies(**kwargs):
        progress_callback = kwargs.get("progress_callback")
        if progress_callback is not None:
            progress_callback(
                {
                    "job": "backtest",
                    "phase": "done",
                    "pct": 100.0,
                    "detail": "Loaded cached results for 1 rows",
                    "active": False,
                }
            )
        return pd.DataFrame(
            [
                {
                    "Ticker": "AAA.DE",
                    "Strategy": kwargs["strategy_name"],
                    "Quality Score": 4.5,
                    "Return (%)": 6.0,
                    "Win Rate (%)": 61.0,
                    "Profit Factor": 1.4,
                    "Sharpe": 1.2,
                    "Max DD (%)": 8.0,
                    "Trades": 5,
                    "Days Since Entry": 4,
                }
            ]
        )

    def fake_set_job_progress(*args, **kwargs):
        captured_progress.append({"args": args, "kwargs": kwargs})

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies", fake_evaluate_strategies
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._set_job_progress", fake_set_job_progress
    )

    response = client.get("/api/backtest/matrix?strategies=ha_breakout")
    assert response.status_code == 200
    run_id = response.json()["run_id"]

    events = client.get(f"/api/backtest/events?run_id={run_id}").json()["events"]
    cached_events = [event for event in events if event["type"] == "lane_cached"]
    assert cached_events
    cached_payload = cached_events[0]["payload"]
    assert cached_payload["strategy"] == "ha_breakout"
    assert cached_payload["cache_hit"] is True
    assert cached_payload["work_key"]
    assert cached_payload["detail"] == "Loaded cached results for 1 rows"
    cached_ticker_events = [
        event
        for event in events
        if event["type"] == "ticker_done" and event["payload"].get("cache_hit")
    ]
    assert cached_ticker_events
    cached_ticker = cached_ticker_events[0]["payload"]
    assert cached_ticker["ticker"] == "AAA.DE"
    assert cached_ticker["trades"] == 5
    assert cached_ticker["scored"] is True
    assert cached_ticker["lane"]["trades"] == 5
    assert cached_ticker["lane"]["scored_tickers"] == 1


def test_job_progress_endpoint_sanitizes_non_finite_payloads():
    app_fast._clear_job_progress()
    app_fast._set_job_progress(
        "backtest",
        "running",
        pct=float("nan"),
        label="Backtest Matrix",
        detail="Streaming live progress",
        payload={
            "backtest_race": {
                "pct": float("nan"),
                "lanes": [
                    {
                        "strategy": "alpha",
                        "avg_quality_score": float("nan"),
                        "structure_axes": {"trend_context": float("inf")},
                    }
                ],
            }
        },
    )

    response = client.get("/api/job-progress")

    assert response.status_code == 200
    data = response.json()
    assert data["pct"] == 0.0
    assert data["payload"]["backtest_race"]["pct"] == 0.0
    lane = data["payload"]["backtest_race"]["lanes"][0]
    assert lane["avg_quality_score"] == 0.0
    assert lane["structure_axes"]["trend_context"] == 0.0

    app_fast._clear_job_progress()


def test_custom_ticker_list_api_roundtrip(monkeypatch, tmp_path):
    config_path = tmp_path / "custom_ticker_list.json"
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.CUSTOM_TICKER_LIST_CONFIG_PATH",
        config_path,
    )

    response = client.get("/api/custom-ticker-list")
    assert response.status_code == 200
    data = response.json()
    assert data["tickers"] == []
    assert data["count"] == 0
    assert data["name"] == "My List"
    assert data["active_name"] == "My List"
    assert data["lists"] == [{"name": "My List", "tickers": [], "count": 0}]

    save_response = client.post(
        "/api/custom-ticker-list",
        json={"name": "Growth Basket", "tickers": ["msft", "aapl", "msft", "  nvda  "]},
    )
    assert save_response.status_code == 200
    saved = save_response.json()
    assert saved["count"] == 3
    assert saved["name"] == "Growth Basket"
    assert saved["active_name"] == "Growth Basket"
    assert saved["tickers"] == ["MSFT", "AAPL", "NVDA"]
    assert saved["lists"] == [
        {"name": "Growth Basket", "tickers": ["MSFT", "AAPL", "NVDA"], "count": 3}
    ]
    assert config_path.exists()

    with open(config_path, "r", encoding="utf-8") as handle:
        persisted = json.load(handle)
    assert persisted["name"] == "Growth Basket"
    assert persisted["tickers"] == ["MSFT", "AAPL", "NVDA"]

    multi_save_response = client.post(
        "/api/custom-ticker-list",
        json={
            "active_name": "Dividend Basket",
            "lists": [
                {"name": "Growth Basket", "tickers": ["MSFT", "AAPL"]},
                {"name": "Dividend Basket", "tickers": ["JNJ", "KO", "PG"]},
            ],
        },
    )
    assert multi_save_response.status_code == 200
    multi_saved = multi_save_response.json()
    assert multi_saved["active_name"] == "Dividend Basket"
    assert multi_saved["name"] == "Dividend Basket"
    assert multi_saved["tickers"] == ["JNJ", "KO", "PG"]
    assert multi_saved["list_count"] == 2
    assert multi_saved["lists"] == [
        {"name": "Growth Basket", "tickers": ["MSFT", "AAPL"], "count": 2},
        {"name": "Dividend Basket", "tickers": ["JNJ", "KO", "PG"], "count": 3},
    ]


def test_ticker_universe_api():
    response = client.get("/api/ticker-universe")
    assert response.status_code == 200
    data = response.json()
    assert "count" in data
    assert "items" in data
    assert isinstance(data["items"], list)
    if data["items"]:
        first = data["items"][0]
        assert "ticker" in first
        assert "name" in first
        assert "label" in first
        assert "exchange" in first


def test_market_status_endpoint(monkeypatch):
    captured = {}

    class FakeRefresher:
        def __init__(
            self, db_path=None, etfs_file=None, collection_mode=None, **kwargs
        ):
            self.db_path = db_path
            captured["etfs_file"] = etfs_file
            captured["collection_mode"] = collection_mode

        def get_status(self, stale_after_days=3):
            captured["stale_after_days"] = stale_after_days
            return {
                "today": "2026-04-23",
                "latest_market_date": "2026-04-15",
                "latest_shortlist_date": "2026-04-15",
                "latest_shortlist_updated_at": "2026-04-23 19:27:36",
                "days_stale": 8,
                "is_stale": True,
                "tracked_tickers": 10,
                "missing_tickers": 2,
                "stale_tickers": 8,
                "missing_examples": ["AAA.DE"],
                "stale_examples": ["BBB.DE"],
            }

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.MarketDataRefresher",
        FakeRefresher,
    )

    response = client.get("/api/market-status?source=sweden")
    assert response.status_code == 200
    data = response.json()
    assert data["days_stale"] == 8
    assert data["is_stale"] is True
    assert data["latest_market_date"] == "2026-04-15"
    assert captured["stale_after_days"] == 0
    assert str(captured["etfs_file"]).endswith("sweden.json")
    assert captured["collection_mode"] == "active"


def test_market_refresh_endpoint(monkeypatch):
    captured = {}

    class FakeRefresher:
        def __init__(
            self, db_path=None, etfs_file=None, collection_mode=None, **kwargs
        ):
            self.db_path = db_path
            captured["etfs_file"] = etfs_file
            captured["collection_mode"] = collection_mode

        def refresh_market_data(
            self,
            depth=400,
            stale_after_days=3,
            force=False,
            max_workers=8,
            rebuild_shortlist=True,
            warmup_days=90,
        ):
            captured.update(
                {
                    "depth": depth,
                    "stale_after_days": stale_after_days,
                    "force": force,
                    "max_workers": max_workers,
                    "rebuild_shortlist": rebuild_shortlist,
                }
            )
            return {
                "today": "2026-04-23",
                "latest_market_date": "2026-04-23",
                "latest_shortlist_date": "2026-04-23",
                "latest_shortlist_updated_at": "2026-04-23 21:00:00",
                "days_stale": 0,
                "is_stale": False,
                "tracked_tickers": 10,
                "missing_tickers": 0,
                "stale_tickers": 0,
                "requested": 8,
                "refreshed": 8,
                "failed": 0,
                "shortlist_rebuilt": True,
                "errors": [],
            }

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.MarketDataRefresher",
        FakeRefresher,
    )

    response = client.post("/api/market-data/refresh?source=sweden")
    assert response.status_code == 200
    data = response.json()
    assert data["refreshed"] == 8
    assert data["shortlist_rebuilt"] is True
    assert data["latest_market_date"] == "2026-04-23"
    assert captured["force"] is True
    assert captured["stale_after_days"] == 0
    assert captured["rebuild_shortlist"] is True
    assert str(captured["etfs_file"]).endswith("sweden.json")
    assert captured["collection_mode"] == "active"


def test_market_refresh_endpoint_can_backfill_only_missing_symbols(monkeypatch):
    captured = {}

    class FakeRefresher:
        def __init__(self, **_kwargs):
            pass

        def refresh_market_data(
            self,
            force=False,
            rebuild_shortlist=True,
            missing_only=False,
            **_kwargs,
        ):
            captured.update(
                {
                    "force": force,
                    "rebuild_shortlist": rebuild_shortlist,
                    "missing_only": missing_only,
                }
            )
            return {
                "requested": 2,
                "refreshed": 2,
                "failed": 0,
                "shortlist_rebuilt": False,
                "cancelled": False,
            }

    monkeypatch.setattr(app_fast, "MarketDataRefresher", FakeRefresher)

    response = client.post(
        "/api/market-data/refresh",
        params={"source": "nasdaq", "force": "false", "missing_only": "true"},
    )

    assert response.status_code == 200
    assert captured == {
        "force": False,
        "rebuild_shortlist": False,
        "missing_only": True,
    }


def test_backtest_endpoint_returns_ranked_metrics(monkeypatch, tmp_path):
    _write_test_dslx_catalog(monkeypatch, tmp_path, "demo")

    fake_df = pd.DataFrame(
        [
            {
                "Ticker": "AAA.DE",
                "Strategy": "demo",
                "Quality Score": 12.34,
                "Return (%)": 18.5,
                "Win Rate (%)": 62.0,
                "Profit Factor": 1.8,
                "Sharpe": 1.4,
                "Max DD (%)": 8.1,
                "Trades": 7,
                "Days Since Entry": 3,
                "Target Hit Rate (%)": 100.0,
                "Target Entries": 1,
                "Target Hits": 1,
                "Target Speed Score (%)": 70.0,
                "Target Days To Hit": 10,
                "Target Exit Return (%)": 25.0,
                "Target Signal Count": 4,
                "Target Unresolved Entries": 0,
            }
        ]
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies",
        lambda **_kwargs: fake_df,
    )

    response = client.get(
        "/api/backtest?strategy=demo&target_return_pct=25&target_horizon_days=30"
    )
    assert response.status_code == 200
    data = response.json()
    assert data["strategy_name"] == "demo"
    assert data["source_type"] == "saved"
    assert data["summary"]["count"] == 1
    assert data["summary"]["avg_sharpe"] == 1.4
    assert data["summary"]["target_hit_rate_pct"] == 100.0
    assert data["summary"]["target_speed_score_pct"] == 70.0
    assert data["summary"]["target_median_days"] == 10.0
    assert data["summary"]["target_entries"] == 1
    assert data["summary"]["target_confidence_low_pct"] < 100.0
    assert data["csv_path"]
    assert data["strategy_axis_catalog"][0]["key"] == "trend_context"
    assert data["strategy_profile"]["structure_score"] == 0
    assert data["strategy_summaries"][0]["structure_score"] == 0
    assert "structure_axes" in data["strategy_summaries"][0]
    assert data["race"]["lanes"][0]["structure_score"] == 0
    exported = pd.read_csv(data["csv_path"])
    assert exported["Trades"].tolist() == [7]
    assert "df" not in exported.columns
    assert data["rows"][0]["ticker"] == "AAA.DE"
    assert data["rows"][0]["quality_score"] == 12.34
    assert data["rows"][0]["target_days_to_hit"] == 10
    assert data["chart"]["data"][0]["type"] == "bar"


def test_backtest_matrix_endpoint_runs_selected_strategies_in_universe(
    monkeypatch, tmp_path
):
    _write_test_dslx_catalog(monkeypatch, tmp_path, "alpha", "beta")

    captured = []

    def fake_evaluate(
        strategy_path=None,
        strategy_name=None,
        exchange=None,
        scan_scope=None,
        ticker_list=None,
        since_days=None,
        progress_callback=None,
        dsl_content=None,
    ):
        captured.append(
            {
                "strategy_path": strategy_path,
                "strategy_name": strategy_name,
                "exchange": exchange,
                "scan_scope": scan_scope,
                "ticker_list": ticker_list,
                "since_days": since_days,
            }
        )
        return pd.DataFrame(
            [
                {
                    "Ticker": f"{strategy_name.upper()}.DE",
                    "Strategy": strategy_name,
                    "Quality Score": 10.0 if strategy_name == "alpha" else 8.0,
                    "Return (%)": 12.0,
                    "Win Rate (%)": 60.0,
                    "Profit Factor": 1.5,
                    "Sharpe": 1.2,
                    "Max DD (%)": 5.0,
                    "Trades": 4,
                    "Days Since Entry": 2,
                }
            ]
        )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies",
        fake_evaluate,
    )

    response = client.get(
        "/api/backtest/matrix?strategies=alpha,beta&scan_scope=xetra&exchange=xetra&signal_days=21"
    )

    assert response.status_code == 200
    data = response.json()
    assert [call["strategy_name"] for call in captured] == ["alpha", "beta"]
    assert all(call["exchange"] == "xetra" for call in captured)
    assert all(call["scan_scope"] == "xetra" for call in captured)
    assert all(call["since_days"] == 21 for call in captured)
    assert data["source_type"] == "saved_matrix"
    assert data["summary"]["strategy_count"] == 2
    assert data["summary"]["count"] == 2
    assert data["metrics"][0]["key"] == "target_hit_rate_pct"
    assert data["strategy_axis_catalog"][0]["key"] == "trend_context"
    assert all("structure_score" in lane for lane in data["strategy_summaries"])
    assert all("structure_axes" in lane for lane in data["strategy_summaries"])
    assert all("structure_tags" in lane for lane in data["strategy_summaries"])
    assert data["rows"][0]["strategy"] == "alpha"
    assert data["rows"][0]["exchange"] == "xetra"
    assert data["csv_path"]
    exported = pd.read_csv(data["csv_path"])
    assert set(exported["Strategy"]) == {"alpha", "beta"}
    assert exported["Trades"].sum() == 8


def test_backtest_matrix_summary_ignores_zero_trade_rows(monkeypatch, tmp_path):
    _write_test_dslx_catalog(monkeypatch, tmp_path, "alpha")

    def fake_evaluate(
        strategy_path=None,
        strategy_name=None,
        exchange=None,
        scan_scope=None,
        ticker_list=None,
        since_days=None,
        progress_callback=None,
        dsl_content=None,
    ):
        return pd.DataFrame(
            [
                {
                    "Ticker": "AAA.DE",
                    "Strategy": strategy_name,
                    "Quality Score": 0.0,
                    "Return (%)": 0.0,
                    "Win Rate (%)": 0.0,
                    "Profit Factor": 0.0,
                    "Sharpe": 0.0,
                    "Max DD (%)": 0.0,
                    "Trades": 0,
                    "Days Since Entry": 0,
                },
                {
                    "Ticker": "BBB.DE",
                    "Strategy": strategy_name,
                    "Quality Score": 15.0,
                    "Return (%)": 12.5,
                    "Win Rate (%)": 65.0,
                    "Profit Factor": 1.9,
                    "Sharpe": 1.6,
                    "Max DD (%)": 4.0,
                    "Trades": 5,
                    "Days Since Entry": 2,
                },
            ]
        )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies",
        fake_evaluate,
    )

    response = client.get(
        "/api/backtest/matrix?strategies=alpha&scan_scope=xetra&exchange=xetra&signal_days=21"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["summary"]["strategy_count"] == 1
    assert data["summary"]["count"] == 2
    assert data["rows"][0]["strategy"] == "alpha"
    assert data["summary"]["avg_return"] == 12.5
    assert data["summary"]["trades"] == 5
    assert data["strategy_summaries"][0]["trades"] == 5


def test_backtest_matrix_all_strategies_limits_nested_parallelism(
    monkeypatch, tmp_path
):
    strategies = ["alpha", "beta", "gamma", "delta", "epsilon"]
    _write_test_dslx_catalog(monkeypatch, tmp_path, *strategies)

    class FakeDb:
        db_path = "fake-db"

        def get_latest_market_date(self):
            return "2026-06-02"

    state = {
        "calls": [],
        "active": 0,
        "max_active": 0,
    }
    lock = threading.Lock()
    first_batch_ready = threading.Event()
    release_first_batch = threading.Event()

    def release_when_batch_ready():
        assert first_batch_ready.wait(timeout=1.0)
        time.sleep(0.05)
        release_first_batch.set()

    releaser = threading.Thread(target=release_when_batch_ready, daemon=True)
    releaser.start()

    def fake_evaluate(
        strategy_path=None,
        strategy_name=None,
        exchange=None,
        scan_scope=None,
        ticker_list=None,
        since_days=None,
        progress_callback=None,
        dsl_content=None,
        max_workers=None,
    ):
        with lock:
            state["calls"].append(
                {
                    "strategy_name": strategy_name,
                    "max_workers": max_workers,
                }
            )
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            if state["active"] >= 4:
                first_batch_ready.set()
        release_first_batch.wait(timeout=1.0)
        with lock:
            state["active"] -= 1
        return pd.DataFrame(
            [
                {
                    "Ticker": f"{strategy_name.upper()}.DE",
                    "Strategy": strategy_name,
                    "Quality Score": 10.0,
                    "Return (%)": 12.0,
                    "Win Rate (%)": 60.0,
                    "Profit Factor": 1.5,
                    "Sharpe": 1.2,
                    "Max DD (%)": 5.0,
                    "Trades": 4,
                    "Days Since Entry": 2,
                }
            ]
        )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("ETF_screener.dashboard.app_fast.get_db", lambda: FakeDb())
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.get_strategies",
        lambda: list(strategies),
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_backtest_universe",
        lambda *args, **kwargs: ("AAA.DE", "BBB.DE"),
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies",
        fake_evaluate,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.os.cpu_count",
        lambda: 8,
    )

    response = client.get("/api/backtest/matrix?all_strategies=true")

    assert response.status_code == 200
    data = response.json()
    assert data["summary"]["strategy_count"] == len(strategies)
    assert {call["strategy_name"] for call in state["calls"]} == set(strategies)
    assert all(call["max_workers"] == 2 for call in state["calls"])
    assert state["max_active"] <= 4


def test_backtest_endpoint_prefers_editor_dslx(monkeypatch, tmp_path):
    _write_test_dslx_catalog(monkeypatch, tmp_path, "saved")

    fake_df = pd.DataFrame(
        [
            {
                "Ticker": "BBB.DE",
                "Strategy": "Editor Draft",
                "Quality Score": 9.87,
                "Return (%)": 6.5,
                "Win Rate (%)": 55.0,
                "Profit Factor": 1.4,
                "Sharpe": 1.1,
                "Max DD (%)": 4.2,
                "Trades": 5,
                "Days Since Entry": 8,
            }
        ]
    )
    captured = {}

    def fake_evaluate(strategy_path=None, dsl_content=None, strategy_name=None):
        captured["strategy_path"] = strategy_path
        captured["dsl_content"] = dsl_content
        captured["strategy_name"] = strategy_name
        return fake_df

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies",
        fake_evaluate,
    )

    editor_dslx = (tmp_path / "strategies" / "dslx" / "saved.dslx").read_text(
        encoding="utf-8"
    )
    response = client.get(
        "/api/backtest", params={"strategy": "saved", "dsl_content": editor_dslx}
    )
    assert response.status_code == 200
    data = response.json()
    assert captured["dsl_content"] == editor_dslx.strip()
    assert captured["strategy_path"] is None
    assert captured["strategy_name"] == "saved"
    assert data["strategy_name"] == "saved"
    assert data["source_type"] == "editor"
    assert data["rows"][0]["ticker"] == "BBB.DE"


def test_backtest_endpoint_forwards_signal_days(monkeypatch, tmp_path):
    _write_test_dslx_catalog(monkeypatch, tmp_path, "age")

    fake_df = pd.DataFrame(
        [
            {
                "Ticker": "CCC.DE",
                "Strategy": "age",
                "Quality Score": 7.77,
                "Return (%)": 4.4,
                "Win Rate (%)": 58.0,
                "Profit Factor": 1.2,
                "Sharpe": 0.9,
                "Max DD (%)": 3.1,
                "Trades": 4,
                "Days Since Entry": 5,
            }
        ]
    )
    captured = {}

    def fake_evaluate(
        strategy_path=None, dsl_content=None, strategy_name=None, since_days=None
    ):
        captured["strategy_path"] = strategy_path
        captured["dsl_content"] = dsl_content
        captured["strategy_name"] = strategy_name
        captured["since_days"] = since_days
        return fake_df

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies",
        fake_evaluate,
    )

    response = client.get("/api/backtest?strategy=age&signal_days=30")
    assert response.status_code == 200
    data = response.json()
    assert captured["since_days"] == 30
    assert (
        captured["strategy_path"]
        .replace("\\", "/")
        .endswith("strategies/dslx/age.dslx")
    )
    assert data["rows"][0]["ticker"] == "CCC.DE"


def test_backtest_endpoint_refreshes_on_gui_request(monkeypatch, tmp_path):
    _write_test_dslx_catalog(monkeypatch, tmp_path, "gui")

    fake_df = pd.DataFrame(
        [
            {
                "Ticker": "EEE.DE",
                "Strategy": "gui",
                "Quality Score": 5.55,
                "Return (%)": 2.2,
                "Win Rate (%)": 49.0,
                "Profit Factor": 1.0,
                "Sharpe": 0.6,
                "Max DD (%)": 2.1,
                "Trades": 2,
                "Days Since Entry": 1,
            }
        ]
    )
    captured = {"refreshed": False}

    def fake_refresh(source=None, **kwargs):
        captured["refreshed"] = True
        captured["source"] = source
        return {"refreshed": 1}

    def fake_evaluate(
        strategy_path=None, dsl_content=None, strategy_name=None, since_days=None
    ):
        return fake_df

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._refresh_market_data_for_gui",
        fake_refresh,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies",
        fake_evaluate,
    )

    response = client.get("/api/backtest?strategy=gui&refresh=true")
    assert response.status_code == 200
    assert captured["refreshed"] is True
    assert captured["source"] is None


def test_backtest_endpoint_still_accepts_since_days_alias(monkeypatch, tmp_path):
    _write_test_dslx_catalog(monkeypatch, tmp_path, "alias")

    fake_df = pd.DataFrame(
        [
            {
                "Ticker": "DDD.DE",
                "Strategy": "alias",
                "Quality Score": 6.66,
                "Return (%)": 3.3,
                "Win Rate (%)": 51.0,
                "Profit Factor": 1.1,
                "Sharpe": 0.7,
                "Max DD (%)": 2.9,
                "Trades": 3,
                "Days Since Entry": 4,
            }
        ]
    )
    captured = {}

    def fake_evaluate(
        strategy_path=None, dsl_content=None, strategy_name=None, since_days=None
    ):
        captured["since_days"] = since_days
        return fake_df

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.evaluate_strategies",
        fake_evaluate,
    )

    response = client.get("/api/backtest?strategy=alias&since_days=14")
    assert response.status_code == 200
    assert captured["since_days"] == 14


def test_backtest_endpoint_returns_empty_without_strategy():
    response = client.get("/api/backtest")
    assert response.status_code == 200
    data = response.json()
    assert data["strategy_name"] == ""
    assert data["source_type"] == "saved"
    assert data["summary"]["count"] == 0
    assert data["summary"]["avg_sharpe"] == 0.0
    assert data["rows"] == []
    assert data["chart"] == {"data": [], "layout": {}}


def test_get_chart_valid_ticker():
    """Verify we can get chart data and that the figure contains expected visual data."""
    with patch(
        "ETF_screener.dashboard.app_fast.MarketDataRefresher.refresh_ticker_data",
        return_value=add_indicators(_make_fake_ohlcv("DTE.DE")),
    ):
        response = client.get("/api/chart/DTE.DE?days=30")
    assert response.status_code == 200
    data = response.json()
    assert "figure" in data

    fig = json.loads(data["figure"])
    assert "data" in fig
    assert "layout" in fig

    trace_has_data = any(
        len(trace.get("y", [])) > 0 or len(trace.get("close", [])) > 0
        for trace in fig["data"]
    )
    assert trace_has_data, "Chart traces are present but contain no data points"

    atr_stop_traces = [
        trace
        for trace in fig["data"]
        if str(trace.get("name", "")) == "Stop Loss (Close - 2×ATR)"
    ]
    assert len(atr_stop_traces) == 1
    assert atr_stop_traces[0]["line"]["dash"] == "dash"

    st_present = any("ST " in str(trace.get("name", "")) for trace in fig["data"])
    print(f"\nSupertrend indicator found: {st_present}")


def test_get_chart_hides_supertrend_overlay_when_event_is_disabled():
    with patch(
        "ETF_screener.dashboard.app_fast.MarketDataRefresher.refresh_ticker_data",
        return_value=add_indicators(_make_fake_ohlcv("DTE.DE")),
    ):
        response = client.get(
            "/api/chart/DTE.DE?days=30&dsl_content=TRIGGER:%20close%20%3E%20ema_50"
        )
    assert response.status_code == 200
    data = response.json()
    fig = json.loads(data["figure"])

    supertrend_traces = [
        trace for trace in fig["data"] if str(trace.get("name", "")) == "Supertrend"
    ]
    assert (
        not supertrend_traces
    ), "Supertrend should stay hidden unless its event is enabled"


def test_get_chart_uses_structural_dslx_without_legacy_aggregated_lane():
    source = """
      strategy chart_structure {
        candle green { when => is_green && rsi(14) > 40 }
        entrystruct { green }
        exitstruct { pass }
      }
      let matches = chart_structure.run()
      matches.show()
    """
    with patch(
        "ETF_screener.dashboard.app_fast.MarketDataRefresher.refresh_ticker_data",
        return_value=add_indicators(_make_fake_ohlcv("DTE.DE")),
    ):
        with patch(
            "ETF_screener.dashboard.app_fast.Backtester.scripted_strategy"
        ) as legacy_strategy:
            response = client.get(
                "/api/chart/DTE.DE",
                params={"days": 30, "dsl_content": source},
            )

    assert response.status_code == 200
    legacy_strategy.assert_not_called()
    figure = json.loads(response.json()["figure"])
    assert all(trace.get("name") != "Aggregated" for trace in figure["data"])
    annotation_text = {
        annotation.get("text") for annotation in figure["layout"]["annotations"]
    }
    assert "<b>Aggregated</b>" not in annotation_text


def test_get_chart_renders_legacy_source_aware_ema_pair():
    """Legacy high/low EMA calls must not fall back to a single close EMA."""
    with patch(
        "ETF_screener.dashboard.app_fast.MarketDataRefresher.refresh_ticker_data",
        return_value=add_indicators(_make_fake_ohlcv("EMAHL.TEST")),
    ):
        response = client.get(
            "/api/chart/EMAHL.TEST",
            params={
                "days": 30,
                "dsl_content": "FILTER: close > ema_high(20) AND close > ema_low(20)",
            },
        )
    assert response.status_code == 200
    fig = json.loads(response.json()["figure"])
    traces_by_name = {str(trace.get("name", "")): trace for trace in fig["data"]}
    assert "EMA 20 High" in traces_by_name
    assert "EMA 20 Low" in traces_by_name
    assert traces_by_name["EMA 20 Low"]["fill"] == "tonexty"
    assert traces_by_name["EMA 20 Low"]["fillcolor"] == "rgba(96, 165, 250, 0.18)"


def test_get_chart_renders_dslx_four_argument_ema_channel():
    """A DSLX EMA low/high band must render both edges and the filled channel."""
    source = """
      strategy channel {
        candles timeframe "1d" as heikin_ashi
        candle inside {
          when => ema("low", 20, "high", 20).body_within
        }
        entrystruct { inside }
        exitstruct { pass }
      }
      let matches = channel.run()
      matches.show()
    """
    with patch(
        "ETF_screener.dashboard.app_fast.MarketDataRefresher.refresh_ticker_data",
        return_value=add_indicators(_make_fake_ohlcv("EMABAND.TEST")),
    ):
        response = client.get(
            "/api/chart/EMABAND.TEST",
            params={"days": 30, "dsl_content": source},
        )

    assert response.status_code == 200
    fig = json.loads(response.json()["figure"])
    traces_by_name = {str(trace.get("name", "")): trace for trace in fig["data"]}
    assert "EMA 20 High" in traces_by_name
    assert "EMA 20 Low" in traces_by_name
    assert traces_by_name["EMA 20 Low"]["fill"] == "tonexty"
    assert traces_by_name["EMA 20 Low"]["fillcolor"] == "rgba(96, 165, 250, 0.18)"


def test_on_demand_fetch_persists():
    """Verify that fetching a new ticker via API actually saves it to the database."""
    ticker = "SAP.DE"
    enriched = add_indicators(_make_fake_ohlcv(ticker))

    def fake_refresh(self, ticker, depth=400, warmup_days=90, min_existing_rows=100):
        self.db.insert_dataframe(enriched, ticker)
        self.storage.save_etf_data(enriched, ticker)
        return enriched

    with patch(
        "ETF_screener.dashboard.app_fast.MarketDataRefresher.refresh_ticker_data",
        fake_refresh,
    ):
        response = client.get(f"/api/chart/{ticker}?days=30")
    assert response.status_code == 200

    from ETF_screener.dashboard.app_fast import get_db

    db = get_db()
    assert db.ticker_exists(ticker), f"Ticker {ticker} was fetched but not found in DB"


def test_database_path_consistency():
    """Verify the dashboard is hitting the same database file as the rest of the app."""
    from ETF_screener.dashboard.app_fast import get_db

    db = get_db()
    expected_path = "data/etf_db/etfs.db"
    assert (
        str(db.db_path).replace("\\", "/").endswith(expected_path)
    ), f"Expected DB path to end with {expected_path}, got {db.db_path}"


def _make_recent_entry_result(age: int = 2) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Date": pd.date_range(end="2024-01-05", periods=5, freq="B"),
            "close": [9.0, 10.0, 11.0, 12.0, 13.0],
            "close_d1": [8.0, 9.0, 10.0, 11.0, 12.0],
            "ema_20": [10.0, 10.0, 10.0, 10.0, 10.0],
            "ema_20_d1": [10.0, 10.0, 10.0, 10.0, 10.0],
            "volume": [1000.0, 1100.0, 1200.0, 1300.0, 1400.0],
            "signal": [0, 0, 1 if age == 2 else 0, 0, 0],
            "exit_condition": [False, False, False, False, False],
        }
    )


def test_screen_endpoint_uses_max_days_from_dsl(monkeypatch):
    class FakeDB:
        def _get_connection(self):
            return object()

    class FakeBacktester:
        def __init__(self):
            self.scripted_strategy = object()

        def run_parallel_backtest(
            self,
            tickers,
            strategy_func,
            days=365,
            strategy_kwargs=None,
        ):
            return [
                {
                    "ticker": "AAA.DE",
                    "df": _make_recent_entry_result(age=2),
                    "total_return_pct": 7.5,
                }
            ]

    monkeypatch.setattr("ETF_screener.dashboard.app_fast.get_db", lambda: FakeDB())
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.pd.read_sql_query",
        lambda query, conn: pd.DataFrame({"ticker": ["AAA.DE"]}),
    )
    monkeypatch.setattr("ETF_screener.dashboard.app_fast.Backtester", FakeBacktester)

    dsl = """
MAX_DAYS: 3
BEGIN SETUP
FILTER: close > ema_20
END
BEGIN TRIGGER
FILTER: close > ema_20 and close_d1 <= ema_20_d1
END
BEGIN EXIT
EXIT: close < ema_20
END
"""

    response = client.get("/api/screen", params={"dsl_content": dsl})
    assert response.status_code == 200
    data = response.json()

    assert data["matches"][0]["ticker"] == "AAA.DE"
    assert data["matches"][0]["days_since_entry"] == 2
    assert data["matches"][0]["status"] == "Recent Entry (2d)"


def test_screen_endpoint_stays_latest_only_without_max_days(monkeypatch):
    class FakeDB:
        def _get_connection(self):
            return object()

    class FakeBacktester:
        def __init__(self):
            self.scripted_strategy = object()

        def run_parallel_backtest(
            self,
            tickers,
            strategy_func,
            days=365,
            strategy_kwargs=None,
        ):
            return [
                {
                    "ticker": "AAA.DE",
                    "df": _make_recent_entry_result(age=2),
                    "total_return_pct": 7.5,
                }
            ]

    monkeypatch.setattr("ETF_screener.dashboard.app_fast.get_db", lambda: FakeDB())
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.pd.read_sql_query",
        lambda query, conn: pd.DataFrame({"ticker": ["AAA.DE"]}),
    )
    monkeypatch.setattr("ETF_screener.dashboard.app_fast.Backtester", FakeBacktester)

    dsl = """
BEGIN SETUP
FILTER: close > ema_20
END
BEGIN TRIGGER
FILTER: close > ema_20 and close_d1 <= ema_20_d1
END
BEGIN EXIT
EXIT: close < ema_20
END
"""

    response = client.get("/api/screen", params={"dsl_content": dsl})
    assert response.status_code == 200
    data = response.json()

    assert data["matches"] == []


def test_shortlist_endpoint_returns_cached_rows(monkeypatch):
    fake_df = pd.DataFrame(
        [
            {
                "ticker": "EUNL.DE",
                "name": "iShares Core MSCI World UCITS ETF",
                "label": "Buy",
                "issuer": "iShares",
                "asset_class": "Equity",
                "region": "Global",
                "close": 102.55,
                "volume": 750000,
                "recent_entry_days": 3,
                "product_score": 84.0,
                "exposure_score": 80.0,
                "technical_score": 72.0,
                "final_score": 78.4,
                "reasons_json": '["Trusted issuer: iShares", "Price above EMA 50"]',
                "components_json": '{"style": "Core Broad Market"}',
                "as_of_date": "2024-04-30",
                "updated_at": "2026-04-23 21:00:00",
            }
        ]
    )

    class FakeEngine:
        def __init__(
            self, db_path=None, metadata_path=None, metadata_map_override=None
        ):
            self.db_path = db_path

        def get_shortlist(
            self,
            limit=50,
            label=None,
            refresh=False,
            max_workers=None,
            tickers=None,
            persist=None,
        ):
            return fake_df

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.ETFShortlistEngine",
        FakeEngine,
    )

    response = client.get("/api/shortlist?limit=5")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 1
    assert data["labels"]["Buy"] == 1
    assert data["rows"][0]["ticker"] == "EUNL.DE"
    assert data["rows"][0]["reasons"] == [
        "Trusted issuer: iShares",
        "Price above EMA 50",
    ]


def test_shortlist_endpoint_honors_scan_scope_list(monkeypatch):
    fake_df = pd.DataFrame(
        [
            {
                "ticker": "SEB-A.ST",
                "name": "SEB A",
                "label": "Watch",
                "issuer": "SEB",
                "asset_class": "Equity",
                "region": "Sweden",
                "close": 145.25,
                "volume": 420000,
                "recent_entry_days": 5,
                "product_score": 70.0,
                "exposure_score": 62.0,
                "technical_score": 66.0,
                "final_score": 67.2,
                "reasons_json": '["Recent signal 5d ago"]',
                "components_json": '{"style": "Sector/Thematic"}',
                "as_of_date": "2026-07-04",
                "updated_at": "2026-07-04 22:00:00",
            }
        ]
    )
    captured = {}
    app_fast._SCOPED_SHORTLIST_CACHE.clear()

    class FakeEngine:
        def __init__(
            self, db_path=None, metadata_path=None, metadata_map_override=None
        ):
            captured["db_path"] = db_path
            captured["metadata_path"] = metadata_path
            captured["metadata_map_override"] = metadata_map_override

        def get_shortlist(
            self,
            limit=50,
            label=None,
            refresh=False,
            max_workers=None,
            tickers=None,
            persist=None,
        ):
            captured["limit"] = limit
            captured["label"] = label
            captured["refresh"] = refresh
            captured["tickers"] = list(tickers or [])
            captured["persist"] = persist
            return fake_df

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.ETFShortlistEngine",
        FakeEngine,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._resolve_shortlist_universe",
        lambda db, scan_scope=None, ticker_list=None: ["SEB-A.ST", "SHB-A.ST"],
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_etf_metadata_map",
        lambda: {
            "SEB-A.ST": {"name": "SEB A"},
            "SHB-A.ST": {"name": "Sv. Handelsbanken A"},
        },
    )

    response = client.get(
        "/api/shortlist?limit=5&scan_scope=list&ticker_list=SEB-A.ST,SHB-A.ST"
    )
    assert response.status_code == 200
    data = response.json()
    assert data["scan_scope"] == "list"
    assert data["source_count"] == 2
    assert data["rows"][0]["ticker"] == "SEB-A.ST"
    assert captured["tickers"] == ["SEB-A.ST", "SHB-A.ST"]
    assert captured["persist"] is False


def test_shortlist_endpoint_caches_scoped_watchlist(monkeypatch):
    fake_df = pd.DataFrame(
        [
            {
                "ticker": "SEB-A.ST",
                "name": "SEB A",
                "label": "Watch",
                "issuer": "SEB",
                "asset_class": "Equity",
                "region": "Sweden",
                "close": 145.25,
                "volume": 420000,
                "recent_entry_days": 5,
                "product_score": 70.0,
                "exposure_score": 62.0,
                "technical_score": 66.0,
                "final_score": 67.2,
                "reasons_json": '["Recent signal 5d ago"]',
                "components_json": '{"style": "Sector/Thematic"}',
                "as_of_date": "2026-07-04",
                "updated_at": "2026-07-04 22:00:00",
            }
        ]
    )
    call_count = {"value": 0}
    app_fast._SCOPED_SHORTLIST_CACHE.clear()

    class FakeEngine:
        def __init__(
            self, db_path=None, metadata_path=None, metadata_map_override=None
        ):
            pass

        def get_shortlist(
            self,
            limit=50,
            label=None,
            refresh=False,
            max_workers=None,
            tickers=None,
            persist=None,
        ):
            call_count["value"] += 1
            return fake_df

    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.ETFShortlistEngine",
        FakeEngine,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._resolve_shortlist_universe",
        lambda db, scan_scope=None, ticker_list=None: ["SEB-A.ST", "SHB-A.ST"],
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._cached_etf_metadata_map",
        lambda: {
            "SEB-A.ST": {"name": "SEB A"},
            "SHB-A.ST": {"name": "Sv. Handelsbanken A"},
        },
    )

    first = client.get(
        "/api/shortlist?limit=5&scan_scope=list&ticker_list=SEB-A.ST,SHB-A.ST"
    )
    second = client.get(
        "/api/shortlist?limit=5&scan_scope=list&ticker_list=SEB-A.ST,SHB-A.ST"
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert call_count["value"] == 1


def test_playbook_endpoint_builds_trade_rows_with_risk_capped_stops(monkeypatch):
    class FakeEngine:
        def __init__(
            self, db_path=None, metadata_path=None, metadata_map_override=None
        ):
            self.db_path = db_path

        def _load_frame(self, ticker):
            if ticker == "AAA.DE":
                return pd.DataFrame(
                    {
                        "Date": pd.date_range("2026-04-06", periods=60, freq="B"),
                        "Close": [100.0] * 60,
                        "Low": [99.0] * 60,
                        "Volume": [300_000] * 60,
                        "EMA_50": [97.5] * 60,
                        "Supertrend": [96.0] * 60,
                        "RSI": [55.0] * 60,
                        "Pullback_Pct": [4.0] * 60,
                        "Signal": ([0] * 58) + [1, 1],
                    }
                )
            if ticker == "BBB.DE":
                return pd.DataFrame(
                    {
                        "Date": pd.date_range("2026-04-06", periods=60, freq="B"),
                        "Close": [90.0] * 60,
                        "Low": [84.0] * 60,
                        "Volume": [300_000] * 60,
                        "EMA_50": [84.0] * 60,
                        "Supertrend": [83.5] * 60,
                        "RSI": [50.0] * 60,
                        "Pullback_Pct": [4.0] * 60,
                        "Signal": ([0] * 55) + [1, 1, 1, 1, 1],
                    }
                )
            return pd.DataFrame(
                {
                    "Date": pd.date_range("2026-04-06", periods=60, freq="B"),
                    "Close": [90.0] * 60,
                    "Low": [89.0] * 60,
                    "Volume": [300_000] * 60,
                    "EMA_50": [85.0] * 60,
                    "Supertrend": [86.0] * 60,
                    "RSI": [55.0] * 60,
                    "Pullback_Pct": [12.0] * 60,
                    "Signal": ([0] * 58) + [1, 1],
                }
            )

        def _build_metadata(self, ticker):
            return {"name": f"{ticker} Fund"}

    class FakeDb:
        db_path = "fake.db"

        def get_latest_market_date(self):
            return "2026-06-25"

        def get_tickers(self):
            return ["AAA.DE", "BBB.DE", "CCC.DE"]

    monkeypatch.setattr("ETF_screener.dashboard.app_fast.get_db", lambda: FakeDb())
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast.ETFShortlistEngine",
        FakeEngine,
    )
    monkeypatch.setattr(
        "ETF_screener.dashboard.app_fast._resolve_shortlist_universe",
        lambda db, scan_scope=None, ticker_list=None: ["AAA.DE", "BBB.DE", "CCC.DE"],
    )

    response = client.get("/api/playbook?risk_pct=5&limit=5")

    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 3
    assert data["risk_pct"] == 5.0
    assert data["summary"]["trade_count"] == 2
    assert data["summary"]["watch_count"] == 1
    assert data["summary"]["risk_capped_count"] == 1
    assert data["rows"][0]["ticker"] == "AAA.DE"
    assert data["rows"][0]["recent_entry_days"] == 0
    assert data["rows"][0]["stop_basis"] == "technical"
    assert data["rows"][0]["stop"] == 99.0
    assert data["rows"][0]["target"] == 102.0
    assert data["rows"][0]["reward_risk_ratio"] == 2.0
    assert data["rows"][0]["decision"] == "Trade"
    assert data["rows"][1]["ticker"] == "BBB.DE"
    assert data["rows"][1]["recent_entry_days"] == 0
    assert data["rows"][1]["stop_basis"] == "risk_cap"
    assert data["rows"][1]["stop"] == 85.5
    assert data["rows"][1]["target"] == 99.0
    assert data["rows"][1]["reward_risk_ratio"] == 2.0
    assert data["rows"][1]["decision"] == "Trade With Tight Cap"
    assert data["rows"][2]["ticker"] == "CCC.DE"
    assert data["rows"][2]["decision"] == "Watch"
    assert data["rows"][2]["final_score"] == 5.0


def test_market_history_endpoint_passes_period_and_progress(monkeypatch):
    captured = {}

    class FakeRefresher:
        def __init__(self, **kwargs):
            pass

        def refresh_market_data(
            self, history_years=0, progress_callback=None, **kwargs
        ):
            captured["years"] = history_years
            captured["progress"] = callable(progress_callback)
            return {"refreshed": 1, "failed": 0}

    monkeypatch.setattr(app_fast, "MarketDataRefresher", FakeRefresher)
    response = client.post(
        "/api/market-data/refresh?source=nasdaq&history_years=10&force=false"
    )
    assert response.status_code == 200
    assert captured == {"years": 10, "progress": True}
    assert client.post("/api/market-data/refresh?history_years=2").status_code == 422
    assert (
        client.post(
            "/api/market-data/refresh?history_years=5&missing_only=true"
        ).status_code
        == 422
    )
