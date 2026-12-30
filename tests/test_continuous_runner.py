import csv
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import threading

import pytest

from ETF_screener.continuous_runner import (
    CSV_COLUMNS,
    CSV_SCHEMA_VERSION,
    DEFAULT_CONFIG_PATH,
    ContinuousRunner,
    ContinuousRunnerConfigError,
    DSLXJob,
    JobPrices,
    LiveProspectScan,
    ProcessLock,
    RunnerAlreadyActiveError,
    RunnerConfig,
    configure_logging,
    load_runner_config,
    main,
    publish_completed_prospects,
    publish_prospect_aggregate,
    publish_match_csv,
    retire_removed_prospects,
)
from ETF_screener.database import MarketDatabase
from ETF_screener.latest_prospects import AGGREGATE_CSV, COMPRESSION_STRATEGY, prospect_exports


def _config(tmp_path: Path) -> RunnerConfig:
    strategy = Path("strategies/dslx/simple_green.dslx").resolve()
    return RunnerConfig(
        path=tmp_path / "runner.json",
        enabled=True,
        cycle_interval_seconds=60,
        retry_initial_seconds=5,
        retry_max_seconds=20,
        universes=("xetra", "nasdaq", "sweden"),
        refresh={},
        jobs=(DSLXJob("simple", strategy, "nasdaq"),),
        matches_csv=tmp_path / "latest.csv",
        status_json=tmp_path / "status.json",
        results_dir=tmp_path / "history",
        history_limit=2,
        lock_file=tmp_path / "runner.lock",
    )


def _row(entry_date: str, ticker: str) -> dict:
    return {
        "schema_version": CSV_SCHEMA_VERSION,
        "entry_date": entry_date,
        "ticker": ticker,
        "name": ticker,
        "strategy": "simple_green",
        "job_name": "simple",
        "scan_scope": "nasdaq",
        "entry_price": 10.0,
        "signal_age": 0,
        "scan_time": "2026-09-25T12:00:00+00:00",
        "required_market_date": "2026-09-25",
        "status": "Entry Signal",
        "open": 9.0,
        "high": 11.0,
        "low": 8.0,
        "close": 10.0,
        "volume": 1000,
        "rsi": 55.0,
        "candles_json": "[]",
    }


def test_default_continuous_runner_config_is_valid():
    config = load_runner_config(DEFAULT_CONFIG_PATH)

    assert config.enabled is True
    assert config.run_mode == "continuous"
    assert config.log_file == Path("logs/continuous-runner.log").resolve()
    assert config.universes == ("xetra", "sweden", "nasdaq", "norway", "denmark")
    assert config.refresh == {
        "depth": 180,
        "stale_after_days": 0,
        "force": False,
        "max_workers": 2,
        "rebuild_shortlist": False,
    }
    assert {job.scan_scope for job in config.jobs} == set(config.universes)
    active_files = set(Path("strategies/dslx").resolve().glob("*.dslx"))
    assert {(job.file, job.scan_scope) for job in config.jobs} == {
        (path, market) for path in active_files for market in config.universes
    }


def test_new_active_strategy_is_discovered_and_published_from_saved_prices(tmp_path, monkeypatch):
    active = tmp_path / "strategies" / "dslx"
    active.mkdir(parents=True)
    archive = active.parent / "archive"
    archive.mkdir()
    original = Path("strategies/dslx/simple_green.dslx").read_text(encoding="utf-8")
    (active / "existing.dslx").write_text(original, encoding="utf-8")
    (archive / "archived.dslx").write_text(original, encoding="utf-8")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    catalogue = config_dir / "xetra.json"
    catalogue.write_text('["ONE.DE"]', encoding="utf-8")
    settings = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    settings.update(universes=["xetra"], dslx_jobs=[{
        "name": "existing", "file": "existing.dslx", "scan_scope": "xetra",
    }])
    config_path = config_dir / "continuous_runner.json"
    config_path.write_text(json.dumps(settings), encoding="utf-8")
    db_path = tmp_path / "market.db"
    monkeypatch.setattr("ETF_screener.continuous_runner.PROJECT_ROOT", tmp_path)
    monkeypatch.setattr("ETF_screener.continuous_runner.UNIVERSE_FILES", {"xetra": catalogue})
    monkeypatch.setattr("ETF_screener.continuous_runner.get_paths", lambda: {"data": {"etf_db": str(db_path)}})
    assert [job.name for job in load_runner_config(config_path).jobs] == ["existing"]

    (active / "new_signal.dslx").write_text(original, encoding="utf-8")
    (active / "draft.dslx").write_text("strategy draft {", encoding="utf-8")
    jobs = load_runner_config(config_path)
    assert [job.name for job in jobs.jobs] == ["existing", "xetra_new_signal"]

    session = "2026-09-25"
    with MarketDatabase(db_path=str(db_path)) as db:
        db.insert_etf_data("ONE.DE", session, 10, 15, 9, 12, 1000)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "database-refresh-sessions.json").write_text(json.dumps({
        "database": str(db_path), "sessions": {"xetra": session},
    }), encoding="utf-8")
    data = tmp_path / "data"
    assert publish_completed_prospects(data, jobs, "xetra") == {"existing": 1, "xetra_new_signal": 1}
    with (prospect_exports(data, "new_signal") / AGGREGATE_CSV).open(newline="") as file:
        assert [row["ticker"] for row in csv.DictReader(file)] == ["ONE.DE"]

    (active / "new_signal.dslx").unlink()
    (active / "existing.dslx").unlink()
    after_removal = load_runner_config(config_path)
    assert after_removal.jobs == ()
    retired = retire_removed_prospects(data, after_removal)
    assert {path.name for path in retired} == {"existing", "new_signal"}
    assert not prospect_exports(data, "new_signal").exists()
    assert not prospect_exports(data, "existing").exists()
    assert all((path / AGGREGATE_CSV).is_file() for path in retired)
    assert retire_removed_prospects(data, after_removal) == []


def test_config_rejects_dslx_path_traversal(tmp_path):
    payload = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    payload["dslx_jobs"][0]["file"] = "../../issues.md"
    path = tmp_path / "runner.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ContinuousRunnerConfigError, match="escapes"):
        load_runner_config(path)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda payload: payload.update(mode="sometimes"), "mode must"),
        (
            lambda payload: payload["refresh"].update(force="false"),
            "refresh.force must",
        ),
        (
            lambda payload: payload.update(cycle_interval_seconds=604_801),
            "between 60 and 604800",
        ),
        (
            lambda payload: payload["dslx_jobs"][0].update(name="../escaped"),
            "safe 1-80 character identifier",
        ),
    ],
)
def test_config_rejects_unbounded_or_loosely_typed_values(tmp_path, mutate, message):
    payload = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    mutate(payload)
    path = tmp_path / "runner.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ContinuousRunnerConfigError, match=message):
        load_runner_config(path)


def test_match_csv_keeps_only_newest_entry_date_and_overwrites(tmp_path):
    path = tmp_path / "latest.csv"

    selected = publish_match_csv(
        path,
        [
            _row("2026-09-24", "OLD"),
            _row("2026-09-25", "AAA"),
            _row("2026-09-25", "BBB"),
        ],
    )

    assert [row["ticker"] for row in selected] == ["AAA", "BBB"]
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["ticker"] for row in rows] == ["AAA", "BBB"]
    assert {row["entry_date"] for row in rows} == {"2026-09-25"}

    publish_match_csv(path, [])
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert tuple(reader.fieldnames or ()) == CSV_COLUMNS
        assert list(reader) == []


def test_prospect_csv_ranks_the_latest_match_per_ticker_and_caps_results(tmp_path):
    file = tmp_path / "latest.csv"
    turnover = "median_turnover_20d"
    rows = [
        {**_row("2026-09-24", "AAA"), "signal_age": 1, turnover: 20},
        {**_row("2026-09-25", "AAA"), turnover: 20},
        {**_row("2026-09-24", "BBB"), "signal_age": 1, turnover: 50},
        {**_row("2026-09-25", "CCC"), turnover: 10},
    ]
    publish_match_csv(file, rows, latest_per_ticker=True, prospect_limit=2)
    with file.open(newline="") as handle:
        entries = list(csv.DictReader(handle))
    assert [(row["rank"], row["ticker"], row["entry_date"]) for row in entries] == [
        ("1", "BBB", "2026-09-24"), ("2", "AAA", "2026-09-25"),
    ]


def test_aggregate_keeps_market_ranks_and_each_markets_latest_session(tmp_path):
    root = prospect_exports(tmp_path, COMPRESSION_STRATEGY)
    nasdaq = root / "nasdaq" / "latest.csv"
    xetra = root / "xetra" / "latest.csv"
    for path, ticker, session in (
        (nasdaq, "AAA", "2026-09-25"), (xetra, "BBB.DE", "2026-09-24"),
    ):
        row = {
            **_row(session, ticker), "scan_scope": path.parent.name,
            "required_market_date": session,
        }
        publish_match_csv(path, [row], latest_per_ticker=True, prospect_limit=20)

    publish_prospect_aggregate(tmp_path, COMPRESSION_STRATEGY)
    with (root / AGGREGATE_CSV).open(newline="") as file:
        rows = list(csv.DictReader(file))
    assert [(row["scan_scope"], row["ticker"], row["rank"], row["required_market_date"]) for row in rows] == [
        ("nasdaq", "AAA", "1", "2026-09-25"), ("xetra", "BBB.DE", "1", "2026-09-24"),
    ]

    publish_match_csv(nasdaq, [], latest_per_ticker=True, prospect_limit=20)
    publish_prospect_aggregate(tmp_path, COMPRESSION_STRATEGY)
    with (root / AGGREGATE_CSV).open(newline="") as file:
        assert [row["ticker"] for row in csv.DictReader(file)] == ["BBB.DE"]


def test_compression_export_waits_for_completed_session_and_retains_recent_matches(tmp_path, monkeypatch):
    session = "2026-09-25"
    db_path = tmp_path / "market.db"
    data = tmp_path / "data"
    monkeypatch.setattr("ETF_screener.continuous_runner.get_paths", lambda: {"data": {"etf_db": str(db_path)}})
    calls = []
    config = load_runner_config()
    config = replace(config, jobs=tuple(job for job in config.jobs if job.file.stem == COMPRESSION_STRATEGY))
    monkeypatch.setattr(ContinuousRunner, "_load_job_prices", lambda *args, **kwargs: JobPrices(session, {}, 2, 2, 2))

    def scan(self, job, scan_time, *, market_date, prospects, prices):
        calls.append((job.scan_scope, market_date))
        assert job.file.name == "ha_compression_breakout.dslx"
        assert prospects
        import hashlib

        rows = [
            {**_row("2026-09-24", "AAA"), "signal_age": 1},
            _row(session, "AAA"),
            {**_row("2026-09-24", "BBB"), "signal_age": 1},
        ]
        return {
            "required_market_date": market_date,
            "strategy_sha256": hashlib.sha256(job.file.read_text().encode()).hexdigest(),
            "fresh_symbols": 2,
            "matches": rows,
        }, rows

    monkeypatch.setattr(ContinuousRunner, "_run_job", scan)
    assert publish_completed_prospects(data, config, "nasdaq") == {}
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "database-refresh-sessions.json").write_text(json.dumps({
        "database": str(db_path), "sessions": {"nasdaq": session, "xetra": "2026-09-24"},
    }))
    assert publish_completed_prospects(data, config, "nasdaq") == {"nasdaq_compression_breakout": 2}
    path = prospect_exports(data, COMPRESSION_STRATEGY) / "nasdaq/latest.csv"
    with path.open(newline="") as file:
        rows = list(csv.DictReader(file))
    assert [(row["ticker"], row["entry_date"]) for row in rows] == [
        ("AAA", session), ("BBB", "2026-09-24"),
    ]
    assert publish_completed_prospects(data, config, "nasdaq") == {}
    assert publish_completed_prospects(data, config, "xetra") == {"xetra_compression_breakout": 2}
    assert publish_completed_prospects(data, config, "sweden") == {}
    assert publish_completed_prospects(data, config, "xetra") == {}
    assert calls == [("nasdaq", session), ("xetra", "2026-09-24")]


def test_live_compression_ranks_each_saved_ticker_before_refresh_completion(tmp_path, monkeypatch):
    session = date(2026, 9, 25)
    data = tmp_path / "data"
    db_path = tmp_path / "market.db"
    catalogue = tmp_path / "xetra.json"
    catalogue.write_text(json.dumps(["ONE.DE", "TWO.DE", "STALE.DE", "BLOCKED.DE"]))
    config = _config(tmp_path)
    job = DSLXJob("green", config.jobs[0].file, "xetra")
    other = DSLXJob("headroom", job.file.with_name("ha_compression_breakout_headroom.dslx"), "xetra")
    config = replace(config, jobs=(job, other))
    monkeypatch.setattr("ETF_screener.continuous_runner.load_runner_config", lambda: config)
    monkeypatch.setattr("ETF_screener.continuous_runner.UNIVERSE_FILES", {"xetra": catalogue})
    monkeypatch.setattr("ETF_screener.continuous_runner._blacklist_tickers", lambda: {"BLOCKED.DE"})
    monkeypatch.setattr("ETF_screener.continuous_runner.get_paths", lambda: {"data": {"etf_db": str(db_path)}})
    output = prospect_exports(data, job.file.stem) / "xetra"
    summary = output / "latest-summary.json"

    def published_tickers():
        with (output / "latest.csv").open(newline="") as file:
            return [row["ticker"] for row in csv.DictReader(file)]

    logs = tmp_path / "logs"
    logs.mkdir()
    sessions = logs / "database-refresh-sessions.json"
    sessions.write_text(json.dumps({
        "database": str(db_path), "sessions": {"xetra": "2026-09-24"},
    }))
    with MarketDatabase(db_path=str(db_path)) as db:
        db.insert_etf_data("STALE.DE", "2026-09-24", 10, 15, 9, 12, 1000)
        db.insert_etf_data("BLOCKED.DE", session.isoformat(), 10, 15, 9, 12, 1000)
        live = LiveProspectScan(data, "xetra", session, db)
        live.ticker_saved("STALE.DE")
        live.ticker_saved("BLOCKED.DE")
        assert not summary.exists()

        db.insert_etf_data("ONE.DE", session.isoformat(), 10, 15, 9, 12, 1000)
        live.ticker_saved("ONE.DE")
        assert published_tickers() == ["ONE.DE"]
        assert json.loads(summary.read_text())["refresh_complete"] is False
        assert (prospect_exports(data, other.file.stem) / AGGREGATE_CSV).is_file()
        assert publish_completed_prospects(data, config, "xetra") == {}

        resumed = LiveProspectScan(data, "xetra", session, db)
        resumed.resume(session, datetime.now(timezone.utc) - timedelta(minutes=1))
        db.insert_etf_data("TWO.DE", session.isoformat(), 10, 15, 9, 12, 1000)
        resumed.ticker_saved("TWO.DE")
        assert published_tickers() == ["ONE.DE", "TWO.DE"]
        assert json.loads(summary.read_text())["fresh_symbols"] == 2

        sessions.write_text(json.dumps({
            "database": str(db_path), "sessions": {"xetra": session.isoformat()},
        }))
        assert publish_completed_prospects(data, config, "xetra") == {"green": 2, "headroom": 0}
        assert json.loads(summary.read_text())["refresh_complete"] is True
        live.ticker_saved("ONE.DE")
        assert published_tickers() == ["ONE.DE", "TWO.DE"]


def test_process_lock_rejects_second_live_owner(tmp_path):
    path = tmp_path / "runner.lock"
    first = ProcessLock(path)
    first.acquire()
    try:
        with pytest.raises(RunnerAlreadyActiveError):
            ProcessLock(path).acquire()
    finally:
        first.release()
    assert not path.exists()


def test_cycle_publishes_snapshot_and_bounded_history(monkeypatch, tmp_path):
    config = _config(tmp_path)
    runner = ContinuousRunner(config)
    monkeypatch.setattr(runner, "_refresh_universes", lambda: ({"nasdaq": {}}, []))
    monkeypatch.setattr(
        runner,
        "_run_job",
        lambda _job, _scan_time: (
            {"job_name": "simple", "matches": []},
            [_row("2026-09-24", "OLD"), _row("2026-09-25", "NEW")],
        ),
    )

    for _ in range(3):
        result = runner.run_cycle()

    assert result["degraded"] is False
    assert len(list(config.results_dir.glob("cycle_*.json"))) == 2
    latest_result = json.loads(
        (config.results_dir / "latest" / "simple.json").read_text(encoding="utf-8")
    )
    assert latest_result["job_name"] == "simple"
    assert latest_result["cycle_finished_at"]
    with config.matches_csv.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["ticker"] for row in rows] == ["NEW"]
    status = json.loads(config.status_json.read_text(encoding="utf-8"))
    assert status["phase"] == "idle"
    assert status["published_matches"] == 1


def test_degraded_cycle_preserves_last_valid_csv(monkeypatch, tmp_path):
    config = _config(tmp_path)
    publish_match_csv(config.matches_csv, [_row("2026-09-24", "KEEP")])
    original = config.matches_csv.read_bytes()
    runner = ContinuousRunner(config)
    monkeypatch.setattr(
        runner,
        "_refresh_universes",
        lambda: ({}, [{"stage": "refresh:nasdaq", "error": "provider failed"}]),
    )
    monkeypatch.setattr(
        runner,
        "_run_job",
        lambda _job, _scan_time: ({"job_name": "simple"}, [_row("2026-09-25", "DROP")]),
    )

    result = runner.run_cycle()

    assert result["degraded"] is True
    assert config.matches_csv.read_bytes() == original


def test_screen_only_cycle_uses_existing_data_without_second_refresh(monkeypatch, tmp_path):
    config = _config(tmp_path)
    runner = ContinuousRunner(config)
    monkeypatch.setattr(
        runner, "_refresh_universes",
        lambda: pytest.fail("a completed refresh must not run again"),
    )
    monkeypatch.setattr(
        runner, "_run_job",
        lambda _job, _scan_time: ({"job_name": "simple"}, [_row("2026-12-02", "FER")]),
    )
    result = runner.run_cycle(skip_refresh=True)
    assert result["degraded"] is False
    assert result["refresh"]["skipped"] == "completed by preceding refresh"
    with config.matches_csv.open(encoding="utf-8", newline="") as handle:
        assert [row["ticker"] for row in csv.DictReader(handle)] == ["FER"]


def test_refresh_continues_in_configured_order_and_reports_symbol_failures(tmp_path):
    config = _config(tmp_path)
    calls = []

    class FakeDatabase:
        def close(self):
            calls.append("closed")

    class FakeRefresher:
        def __init__(self, *, etfs_file, **_kwargs):
            self.scope = Path(etfs_file).stem
            calls.append(self.scope)
            if self.scope == "xetra":
                raise RuntimeError("xetra provider unavailable")
            self.db = FakeDatabase()

        def refresh_market_data(self, **_kwargs):
            return {"failed": 2 if self.scope == "nasdaq" else 0}

    runner = ContinuousRunner(config, refresher_factory=FakeRefresher)

    summaries, errors = runner._refresh_universes()

    assert [value for value in calls if value != "closed"] == [
        "xetra",
        "nasdaq",
        "sweden",
    ]
    assert calls.count("closed") == 2
    assert summaries["xetra"]["error"] == "xetra provider unavailable"
    assert {error["stage"] for error in errors} == {
        "refresh:xetra",
        "refresh:nasdaq",
    }


def test_continuous_mode_stops_without_starting_overlapping_cycle(
    monkeypatch, tmp_path
):
    stop_event = threading.Event()
    runner = ContinuousRunner(_config(tmp_path), stop_event=stop_event)
    calls = []

    def one_cycle():
        calls.append("cycle")
        stop_event.set()
        return {"degraded": False}

    monkeypatch.setattr(runner, "run_cycle", one_cycle)

    assert runner.run_continuous() == 0
    assert calls == ["cycle"]


def test_continuous_mode_uses_bounded_backoff_then_normal_interval(
    monkeypatch, tmp_path
):
    class RecordingStopEvent:
        def __init__(self):
            self.stopped = False
            self.waits = []

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            self.waits.append(seconds)
            if len(self.waits) == 2:
                self.stopped = True

    stop_event = RecordingStopEvent()
    runner = ContinuousRunner(_config(tmp_path), stop_event=stop_event)
    outcomes = iter(({"degraded": True}, {"degraded": False}))
    monkeypatch.setattr(runner, "run_cycle", lambda: next(outcomes))
    monkeypatch.setattr(runner, "_write_status", lambda **_values: None)

    assert runner.run_continuous() == 0
    assert stop_event.waits == [5, 60]


def test_configured_log_is_bounded_and_redacts_common_secret_forms(tmp_path):
    config = _config(tmp_path)
    config = RunnerConfig(
        **{
            **config.__dict__,
            "log_file": tmp_path / "runner.log",
            "log_max_bytes": 100_000,
            "log_backup_count": 2,
        }
    )
    package_logger = logging.getLogger("ETF_screener")
    original_handlers = list(package_logger.handlers)
    try:
        configure_logging(config)
        package_logger.warning(
            "provider api_key=visible token: also-visible Authorization: Bearer nope"
        )
        for handler in package_logger.handlers:
            handler.flush()
        content = config.log_file.read_text(encoding="utf-8")
        assert "visible" not in content
        assert "also-visible" not in content
        assert "nope" not in content
        assert content.count("<redacted>") == 3
    finally:
        for handler in list(package_logger.handlers):
            if handler not in original_handlers:
                package_logger.removeHandler(handler)
                handler.close()


def test_config_mode_runs_one_cycle_and_returns_nonzero_when_degraded(
    monkeypatch, tmp_path
):
    config = _config(tmp_path)
    config = RunnerConfig(**{**config.__dict__, "run_mode": "once"})
    calls = []

    class FakeRunner:
        def __init__(self, loaded_config, **_kwargs):
            assert loaded_config is config

        def run_cycle(self):
            calls.append("cycle")
            return {"degraded": True}

    monkeypatch.setattr(
        "ETF_screener.continuous_runner.load_runner_config", lambda _path: config
    )
    monkeypatch.setattr("ETF_screener.continuous_runner.ContinuousRunner", FakeRunner)
    monkeypatch.setattr(
        "ETF_screener.continuous_runner._install_signal_handlers",
        lambda _event: None,
    )

    assert main(["--config", str(config.path)]) == 1
    assert calls == ["cycle"]
