from fastapi.testclient import TestClient
import pandas as pd

from ETF_screener.dashboard import app_fast
from ETF_screener.dashboard.app_fast import app
from ETF_screener.sliding_window_research import ENTRY_MATCH_CACHE

client = TestClient(app)


def test_backtester_tab_exposes_separate_research_controls():
    response = client.get("/")

    assert response.status_code == 200
    assert 'id="bt-mode-research"' in response.text
    assert 'id="research-history-years"' in response.text
    assert 'id="research-run-btn"' in response.text
    assert 'id="research-content"' in response.text
    assert 'id="research-download-btn"' in response.text
    assert 'id="research-window-count"' in response.text
    assert 'id="research-hit-rate"' in response.text
    assert 'id="research-success-failure"' in response.text
    assert 'id="research-cache-count"' in response.text
    assert 'id="research-pattern-explorer"' in response.text
    assert 'id="research-pattern-feature"' in response.text
    assert 'id="research-pattern-heatmap"' in response.text
    assert 'id="research-entry-strategy"' in response.text
    assert 'id="research-entry-candle"' not in response.text


def test_research_endpoint_returns_summary_preview_and_download(monkeypatch):
    def fake_execute(**kwargs):
        assert kwargs == {
            "scan_scope": "nasdaq",
            "ticker_list": None,
            "target_return_pct": 12.5,
            "max_window_days": 20,
            "history_years": 3,
        }
        return {
            "summary": {
                "tickers_scanned": 2,
                "successful_windows": 1,
                "median_days_to_target": 4.0,
            },
            "rows": [{"ticker": "ABC", "days_to_target": 4}],
            "preview_limit": 100,
            "csv_filename": "sliding_window_research_test.csv",
            "download_url": (
                "/api/research/sliding-window/download?"
                "filename=sliding_window_research_test.csv"
            ),
            "parameters": kwargs,
        }

    monkeypatch.setattr(app_fast, "_execute_sliding_window_research", fake_execute)

    response = client.get(
        "/api/research/sliding-window",
        params={
            "scan_scope": "nasdaq",
            "target_return_pct": 12.5,
            "max_window_days": 20,
            "history_years": "3",
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["successful_windows"] == 1
    assert payload["rows"] == [{"ticker": "ABC", "days_to_target": 4}]
    progress = client.get("/api/job-progress").json()
    assert progress["job"] == "sliding-window-research"
    assert progress["phase"] == "done"
    assert progress["pct"] == 100.0


def test_research_endpoint_validates_parameters():
    assert (
        client.get("/api/research/sliding-window?target_return_pct=0").status_code
        == 400
    )
    assert (
        client.get("/api/research/sliding-window?max_window_days=0").status_code == 400
    )
    assert client.get("/api/research/sliding-window?history_years=2").status_code == 400


def test_research_endpoint_uses_only_valid_active_dslx_entry_files(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(app_fast, "DSLX_STRATEGY_DIRECTORY", tmp_path)
    (tmp_path / "green.dslx").write_text(
        "strategy green {\n"
        '  candles timeframe "1d" as regular\n'
        "  scan latest\n"
        "  candle trigger { when => is_green }\n"
        "  candle breakdown { when => is_red }\n"
        "  entrystruct { trigger }\n"
        "  exitstruct { breakdown }\n"
        "}\n"
        "let matches = green.run()\n"
        "matches.show()\n",
        encoding="utf-8",
    )
    (tmp_path / "bad.dslx").write_text("invalid", encoding="utf-8")
    observed = {}

    def fake_execute(**kwargs):
        observed.update(kwargs)
        return {"summary": {"tickers_scanned": 0, "successful_windows": 0}}

    monkeypatch.setattr(app_fast, "_execute_sliding_window_research", fake_execute)
    response = client.get(
        "/api/research/sliding-window",
        params={
            "entry_strategy": "green",
            "scan_scope": "nasdaq",
        },
    )

    assert response.status_code == 200
    assert observed["entry_strategy"] == "green"
    assert "entry_candle" not in observed
    assert observed["entry_interpreter"].strategy.name == "green"
    assert (
        client.get(
            "/api/research/sliding-window/entry-candles",
            params={"entry_strategy": "green"},
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/api/research/sliding-window", params={"entry_strategy": "../green"}
        ).status_code
        == 400
    )
    assert (
        client.get(
            "/api/research/sliding-window", params={"entry_strategy": "missing"}
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/api/research/sliding-window", params={"entry_strategy": "bad"}
        ).status_code
        == 422
    )


def test_research_csv_download_is_scoped_to_research_exports(monkeypatch, tmp_path):
    monkeypatch.setattr(app_fast, "RESEARCH_EXPORTS_DIR", tmp_path)
    export = tmp_path / "sliding_window_research_test.csv"
    export.write_text("ticker,profit_pct\nABC,12.5\n", encoding="utf-8")

    response = client.get(
        "/api/research/sliding-window/download",
        params={"filename": export.name},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "ABC,12.5" in response.text
    assert (
        client.get(
            "/api/research/sliding-window/download",
            params={"filename": "../secret.csv"},
        ).status_code
        == 400
    )


def test_research_pattern_endpoint_aggregates_full_export(monkeypatch, tmp_path):
    monkeypatch.setattr(app_fast, "RESEARCH_EXPORTS_DIR", tmp_path)
    export = tmp_path / "sliding_window_research_patterns.csv"
    pd.DataFrame(
        {
            "target_hit": [1, 0, 1, 0],
            "ema_20_slope_pct_10": [0.1, 0.2, 0.3, 0.4],
            "ema_50_slope_pct_20": [0.4, 0.3, 0.2, 0.1],
        }
    ).to_csv(export, index=False)

    response = client.get(
        "/api/research/sliding-window/patterns",
        params={
            "filename": export.name,
            "feature": "ema_20_slope_pct_10",
            "x_feature": "ema_20_slope_pct_10",
            "y_feature": "ema_50_slope_pct_20",
            "bins": 4,
            "minimum_cell_count": 1,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["overall"]["labeled_count"] == 4
    assert payload["single"]["usable_count"] == 4
    assert payload["heatmap"]["usable_count"] == 4


def test_research_pattern_endpoint_validates_export_and_features(monkeypatch, tmp_path):
    monkeypatch.setattr(app_fast, "RESEARCH_EXPORTS_DIR", tmp_path)
    export = tmp_path / "sliding_window_research_patterns.csv"
    pd.DataFrame({"target_hit": [1], "ema_20_slope_pct_10": [0.1]}).to_csv(
        export, index=False
    )

    unsafe = client.get(
        "/api/research/sliding-window/patterns", params={"filename": "../x.csv"}
    )
    unknown = client.get(
        "/api/research/sliding-window/patterns",
        params={"filename": export.name, "feature": "Close"},
    )

    assert unsafe.status_code == 400
    assert unknown.status_code == 400


def test_subsequent_parameter_run_reuses_prepared_ticker_frame(monkeypatch, tmp_path):
    class FakeDb:
        def __init__(self):
            self.load_calls = 0
            self.revision = "2026-09-14:1:253:0"
            self.target_close = 110.0
            self.last_close = 111.0

        def get_latest_market_date(self):
            return "2026-09-14"

        def get_ticker_market_revisions(self):
            return {"ABC": self.revision}

        def get_ohlcv_frames(self, tickers):
            self.load_calls += 1
            close = [100.0] * 249 + [100.0, 105.0, self.target_close, self.last_close]
            return {
                "ABC": pd.DataFrame(
                    {
                        "Date": pd.date_range(
                            "2020-01-01", periods=len(close), freq="B"
                        ),
                        "Close": close,
                    }
                )
            }

        def close(self):
            return None

    fake_db = FakeDb()
    app_fast.PREPARED_FRAME_CACHE.clear()
    monkeypatch.setattr(app_fast, "get_db", lambda: fake_db)
    monkeypatch.setattr(
        app_fast, "_resolve_shortlist_universe", lambda **_kwargs: ["ABC"]
    )
    monkeypatch.setattr(
        app_fast,
        "_write_sliding_window_research_csv",
        lambda _frame: tmp_path / "sliding_window_research_test.csv",
    )

    first = app_fast._execute_sliding_window_research(
        scan_scope="nasdaq",
        ticker_list=None,
        target_return_pct=5,
        max_window_days=3,
        history_years=None,
    )
    second = app_fast._execute_sliding_window_research(
        scan_scope="nasdaq",
        ticker_list=None,
        target_return_pct=10,
        max_window_days=3,
        history_years=None,
    )
    fake_db.revision = "2026-09-14:1:253:1"
    fake_db.target_close = 90.0
    fake_db.last_close = 90.0
    corrected = app_fast._execute_sliding_window_research(
        scan_scope="nasdaq",
        ticker_list=None,
        target_return_pct=10,
        max_window_days=3,
        history_years=None,
    )

    assert fake_db.load_calls == 2
    assert first["summary"]["cache_misses"] == 1
    assert second["summary"]["cache_hits"] == 1
    assert corrected["summary"]["cache_misses"] == 1
    assert second["summary"]["successful_windows"] == 1
    assert corrected["summary"]["successful_windows"] == 0
    assert corrected["summary"]["median_days_to_target"] == 0.0
    app_fast.PREPARED_FRAME_CACHE.clear()


def test_dslx_research_export_uses_matching_entry_candles(monkeypatch, tmp_path):
    close = [100.0] * 249 + [100.0, 90.0, 80.0, 85.0, 110.0, 115.0]
    frame = pd.DataFrame(
        {
            "Date": pd.date_range("2020-01-01", periods=len(close), freq="B"),
            "Close": close,
        }
    )
    frame["Open"] = frame["Close"] + 1
    frame.loc[[249, 251], "Open"] = frame.loc[[249, 251], "Close"] - 1
    frame["High"] = frame[["Open", "Close"]].max(axis=1) + 1
    frame["Low"] = frame[["Open", "Close"]].min(axis=1) - 1
    frame["Volume"] = 1000

    class FakeDb:
        def get_latest_market_date(self):
            return "2026-09-14"

        def get_ticker_latest_dates(self):
            return {"ABC": "2026-09-14"}

        def get_ohlcv_frames(self, _tickers):
            return {"ABC": frame}

        def close(self):
            pass

    strategy_source = (
        "strategy green {\n"
        '  candles timeframe "1d" as regular\n'
        "  scan latest\n"
        "  candle trigger { when => is_green }\n"
        "  entrystruct { trigger }\n"
        "  exitstruct { pass }\n"
        "}\n"
        "let matches = green.run()\n"
        "matches.show()\n"
    )
    monkeypatch.setattr(app_fast, "get_db", FakeDb)
    monkeypatch.setattr(app_fast, "RESEARCH_EXPORTS_DIR", tmp_path)
    monkeypatch.setattr(
        app_fast, "load_strategy_content", lambda _name: strategy_source
    )
    resolved_universe_kwargs = {}

    def resolve_universe(**kwargs):
        resolved_universe_kwargs.update(kwargs)
        return ["ABC"]

    monkeypatch.setattr(app_fast, "_resolve_shortlist_universe", resolve_universe)
    app_fast.PREPARED_FRAME_CACHE.clear()
    ENTRY_MATCH_CACHE.clear()

    result = app_fast._execute_sliding_window_research(
        scan_scope="nasdaq",
        ticker_list=None,
        target_return_pct=20,
        max_window_days=2,
        history_years=None,
        entry_strategy="green",
    )

    export = pd.read_csv(tmp_path / result["csv_filename"])
    assert result["summary"]["entry_matches"] == 2
    assert resolved_universe_kwargs["apply_nasdaq_vitality_filter"] is False
    assert result["summary"]["windows_completed"] == 2
    assert export["entry_strategy"].tolist() == ["green", "green"]
    assert "entry_candle" not in export.columns
    assert result["entry_columns"] == [
        {"column": "entry_trigger_date", "label": "trigger: date"},
        {"column": "entry_trigger_is_green", "label": "trigger: is_green"},
    ]
    assert export["entry_trigger_is_green"].tolist() == [True, True]
    assert export["start_date"].tolist() == [
        frame.loc[249, "Date"].strftime("%Y-%m-%d"),
        frame.loc[251, "Date"].strftime("%Y-%m-%d"),
    ]
    repeated = app_fast._execute_sliding_window_research(
        scan_scope="nasdaq",
        ticker_list=None,
        target_return_pct=10,
        max_window_days=2,
        history_years=None,
        entry_strategy="green",
    )
    assert result["summary"]["entry_cache_misses"] == 1
    assert repeated["summary"]["entry_cache_hits"] == 1
    app_fast.PREPARED_FRAME_CACHE.clear()
    ENTRY_MATCH_CACHE.clear()
