import importlib.util
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "refresh-databases.py"


def _load_worker():
    spec = importlib.util.spec_from_file_location("refresh_databases_worker", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_added_nasdaq_ticker_reopens_checked_session(tmp_path, monkeypatch):
    from ETF_screener import continuous_runner

    worker = _load_worker()
    spec = importlib.util.spec_from_file_location("add_market_ticker", SCRIPT.with_name("add-market-ticker.py"))
    register = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(register)
    config = tmp_path / "config"
    config.mkdir()
    (config / "logon-refresh.json").write_text((worker.ROOT / "config/logon-refresh.json").read_text())
    catalogue = config / "nasdaq.json"
    catalogue.write_text('{"OLD": {"status": "active"}}')
    stock_list = tmp_path / "nasdaq-stocks-only.json"
    stock_list.write_text('{"tickers": ["OLD"]}')
    monkeypatch.setattr(continuous_runner, "NASDAQ_STOCK_LIST", stock_list)
    monkeypatch.setattr(continuous_runner, "UNIVERSE_FILES", {"nasdaq": catalogue})
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    db_path = tmp_path / "data.db"
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(db_path)}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda *_: date(2026, 12, 18))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--complete", "--sources", "nasdaq"])
    monkeypatch.setenv("STOCK_SCREENER_QUEUE_SESSION", "0")

    state_path = tmp_path / "logs/database-refresh-sessions.json"
    state_path.parent.mkdir()
    state_path.write_text(json.dumps({
        "database": str(db_path), "sessions": {"nasdaq": "2026-12-18"},
    }))
    calls = []

    class Refresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            calls.append(kwargs["expected_market_day"])
            return {"refreshed": 1, "failed": 0, "remaining_tickers": 0}

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", Refresher)
    assert worker.main() == 0
    assert calls == []
    assert register.add_ticker(tmp_path, "nasdaq", "newco", name="New Company", asset_class="SHARES")
    assert not register.add_ticker(tmp_path, "nasdaq", "NEWCO", name="", asset_class="SHARES")
    job = continuous_runner.DSLXJob("compression", tmp_path / "unused.dslx", "nasdaq")
    assert continuous_runner._job_catalogue_tickers(job, stock_list, prospects=True) == ["OLD", "NEWCO"]
    assert worker.main() == 0
    assert calls == [date(2026, 12, 18)]
    assert json.loads(state_path.read_text())["registered_tickers"] == {"nasdaq": ["NEWCO"]}
    assert worker.main() == 0
    assert len(calls) == 1


def test_refresh_windows_follow_each_markets_calendar():
    worker = _load_worker()
    early = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    assert worker.latest_ready_session("xetra", early) == date(2026, 12, 23)
    assert worker.latest_ready_session("sweden", early) == date(2026, 12, 23)
    assert worker.latest_ready_session("nasdaq", early) == date(2026, 12, 22)

    late = datetime(2026, 12, 24, 22, 0, tzinfo=timezone.utc)
    assert worker.latest_ready_session("xetra", late) == date(2026, 12, 23)
    assert worker.latest_ready_session("sweden", late) == date(2026, 12, 23)
    assert worker.latest_ready_session("nasdaq", late) == date(2026, 12, 24)


def test_norway_and_denmark_refresh_windows_and_exchange_holidays():
    worker = _load_worker()
    after_oslo = datetime(2026, 12, 30, 16, 20, tzinfo=timezone.utc)
    assert worker.latest_ready_session("norway", after_oslo) == date(2026, 12, 30)
    assert worker.latest_ready_session("denmark", after_oslo) == date(2026, 12, 29)
    holiday = datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc)
    assert worker.latest_ready_session("norway", holiday) == date(2026, 12, 30)
    assert worker.latest_ready_session("denmark", holiday) == date(2026, 12, 30)


def test_manual_intraday_session_only_during_nasdaq_trading():
    worker = _load_worker()
    completed = date(2026, 12, 15)
    assert worker.manual_intraday_session(
        datetime(2026, 12, 16, 19, 0, tzinfo=timezone.utc), completed
    ) == date(2026, 12, 16)
    assert worker.manual_intraday_session(
        datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc), completed
    ) is None
    assert worker.manual_intraday_session(
        datetime(2026, 12, 16, 22, 0, tzinfo=timezone.utc), completed
    ) is None


def test_manual_refresh_uses_json_intraday_age(tmp_path, monkeypatch):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "MSFT"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
            "max_intraday_age_hours": 4,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(
        worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}}
    )
    monkeypatch.setattr(
        worker, "latest_ready_session", lambda source, now: date(2026, 12, 15)
    )
    monkeypatch.setattr(
        worker, "manual_intraday_session", lambda now, completed: date(2026, 12, 16)
    )
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--manual"])
    captured = {}

    class FakeRefresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            captured.update(kwargs)
            return {"refreshed": 0, "failed": 0, "remaining_tickers": 0}

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    before = datetime.now(timezone.utc)
    assert worker.main() == 0
    after = datetime.now(timezone.utc)
    assert captured["expected_market_day"] == date(2026, 12, 16)
    assert before - timedelta(hours=4) <= captured["recheck_before"] <= after - timedelta(hours=4)


def test_storage_readiness_waits_for_usb_drive(monkeypatch, capsys):
    worker = _load_worker()
    attempts = []
    sleeps = []

    def paths():
        attempts.append(1)
        if len(attempts) < 3:
            raise RuntimeError("Stock Screener storage is unavailable at F:")
        return {"data": {"etf_db": "prices.db"}}

    monkeypatch.setattr(worker, "get_paths", paths)
    monkeypatch.setattr(worker.clock_time, "sleep", sleeps.append)
    assert worker.ready_paths()["data"]["etf_db"] == "prices.db"
    assert sleeps == [5, 10]
    assert "External storage is not ready" in capsys.readouterr().out


def test_storage_readiness_retries_failed_preflight(monkeypatch):
    worker = _load_worker()
    attempts = []
    waits = []
    monkeypatch.setattr(worker, "get_paths", lambda: {"external_storage_root": "F:/prices"})

    def probe(paths):
        attempts.append(paths)
        if len(attempts) == 1:
            raise RuntimeError("Stock Screener storage is unavailable: write failed")

    monkeypatch.setattr(worker, "verify_external_storage", probe)
    monkeypatch.setattr(worker.clock_time, "sleep", waits.append)
    assert worker.ready_paths() == {"external_storage_root": "F:/prices"}
    assert len(attempts) == 2
    assert waits == [5]


def test_exhausted_storage_preflight_returns_retryable_exit_code(monkeypatch, capsys):
    worker = _load_worker()
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--manual"])

    def unavailable():
        raise RuntimeError("Stock Screener storage is unavailable: read-back failed")

    monkeypatch.setattr(worker, "ready_paths", unavailable)
    assert worker.main() == 5
    assert "External storage preflight failed" in capsys.readouterr().err


def test_probe_checks_provider_before_starting_full_refresh(tmp_path, monkeypatch):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "logon-refresh.json").write_text(
        json.dumps(
            {
                "sources": ["nasdaq"],
                "probe_symbols": ["AAPL", "ROKU"],
                "no_data_streak_limit": 12,
                "max_tickers_per_run": 100,
                "log_every_successes": 25,
                "keep_progress_entries": 100,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(
        worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}}
    )
    monkeypatch.setattr(
        worker, "latest_ready_session", lambda source, now: date(2026, 11, 27)
    )
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--probe"])
    calls = []

    class FakeFetcher:
        recovered = False

        def fetch_historical_data(self, symbol, **kwargs):
            calls.append(symbol)
            if not self.recovered:
                raise ValueError("No data found")
            return pd.DataFrame({"Date": [pd.Timestamp("2026-11-27")]})

    class FakeRefresher:
        def __init__(self, **kwargs):
            calls.append("refresh started")
            self.db = self

        def refresh_market_data(self, **kwargs):
            calls.append("refresh completed")
            return {"refreshed": 1, "failed": 0, "cancelled": False}

        def close(self):
            pass

    monkeypatch.setattr(worker, "YFinanceFetcher", FakeFetcher)
    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)

    assert worker.main() == 4
    assert calls == ["AAPL"]
    assert not (tmp_path / "logs" / "database-refresh-sessions.json").exists()

    FakeFetcher.recovered = True
    calls.clear()
    assert worker.main() == 0
    assert calls == ["AAPL", "ROKU", "refresh started", "refresh completed"]
    state = json.loads(
        (tmp_path / "logs" / "database-refresh-sessions.json").read_text(encoding="utf-8")
    )
    assert state["sessions"] == {"nasdaq": "2026-11-27"}


def test_only_no_data_ticker_errors_still_complete_session(tmp_path, monkeypatch):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "ROKU"],
            "no_data_streak_limit": 100, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda source, now: date(2026, 11, 27))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])

    class FakeRefresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            for index in range(31):
                kwargs["on_ticker_failed"](
                    f"BAD{index}", ValueError(f"No data found for symbol: BAD{index}")
                )
            return {
                "refreshed": 99, "failed": 31, "cancelled": False,
                "remaining_tickers": 0,
                "errors": [
                    {"ticker": f"BAD{index}", "error": f"No data found for symbol: BAD{index}"}
                    for index in range(25)
                ],
            }

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == 0
    state = json.loads((tmp_path / "logs/database-refresh-sessions.json").read_text(encoding="utf-8"))
    assert state["sessions"]["nasdaq"] == "2026-11-27"


def test_complete_mode_finishes_full_session_without_batch_limit(tmp_path, monkeypatch, capsys):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "ROKU"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda source, now: date(2026, 11, 30))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--complete", "--progress-events"])
    limits = []

    class FakeRefresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            limits.append(kwargs["max_tickers"])
            kwargs["progress_callback"]({
                "phase": "refreshing", "detail": "25/100 tickers processed · AAPL · 0 failed",
                "pct": 23.75, "active": True,
            })
            return {"refreshed": 5046, "failed": 0, "remaining_tickers": 0}

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == 0
    assert limits == [None]
    output = capsys.readouterr().out
    assert 'REFRESH_PROGRESS {"phase": "refreshing", "completed": 25' in output
    event = next(json.loads(line) for line in output.splitlines() if line.startswith('{"source":'))
    assert event["source"] == "nasdaq"
    assert event["completed"] is True
    state = json.loads((tmp_path / "logs/database-refresh-sessions.json").read_text(encoding="utf-8"))
    assert state["sessions"]["nasdaq"] == "2026-11-30"


@pytest.mark.parametrize("remaining_tickers,expected_events", [(0, 1), (1, 0)])
def test_ticker_events_wait_for_completed_market(
    tmp_path, monkeypatch, capsys, remaining_tickers, expected_events
):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "MSFT"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(
        worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}}
    )
    monkeypatch.setattr(
        worker, "latest_ready_session", lambda source, now: date(2026, 12, 18)
    )
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--complete"])
    monkeypatch.setenv("STOCK_SCREENER_EMIT_TICKER_EVENTS", "1")

    class FakeRefresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            kwargs["on_ticker_refreshed"]("AAPL")
            return {
                "refreshed": 1, "failed": 0,
                "remaining_tickers": remaining_tickers,
            }

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == (0 if expected_events else 3)
    events = [
        line for line in capsys.readouterr().out.splitlines()
        if line.startswith("REFRESH_TICKER ")
    ]
    assert len(events) == expected_events
    if events:
        assert json.loads(events[0].removeprefix("REFRESH_TICKER ")) == {
            "source": "nasdaq", "ticker": "AAPL", "session": "2026-12-18",
        }


def test_sources_override_runs_all_server_markets(tmp_path, monkeypatch):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "MSFT"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(
        worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}}
    )
    monkeypatch.setattr(
        worker, "latest_ready_session", lambda source, now: date(2026, 12, 18)
    )
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPT), "--sources", "xetra", "sweden", "nasdaq",
    ])
    sources = []

    class FakeRefresher:
        def __init__(self, **kwargs):
            sources.append(kwargs["etfs_file"])
            self.db = self

        def refresh_market_data(self, **kwargs):
            return {"refreshed": 0, "failed": 0, "remaining_tickers": 0}

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == 0
    assert sources == [
        "config/xetra.json", "config/sweden.json", "config/nasdaq.json",
    ]


def test_manual_refresh_uses_latest_completed_session(tmp_path, monkeypatch):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "MSFT"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda source, now: date(2026, 12, 1))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--manual"])
    expected_days = []

    class FakeRefresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            expected_days.append(kwargs["expected_market_day"])
            return {"refreshed": 0, "failed": 0, "remaining_tickers": 0}

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == 0
    assert expected_days == [date(2026, 12, 1)]


def test_provider_circuit_breaker_is_failure_not_request_budget(tmp_path, monkeypatch):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "ROKU"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda source, now: date(2026, 11, 30))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--complete"])

    class FakeRefresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            return {
                "refreshed": 0, "failed": 12, "remaining_tickers": 5034,
                "cancelled": True,
            }

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == 1
    assert not (tmp_path / "logs/database-refresh-sessions.json").exists()


@pytest.mark.parametrize("provider_healthy", [True, False])
def test_no_data_streak_checks_reference_symbols_before_stopping(
    tmp_path, monkeypatch, capsys, provider_healthy
):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "MSFT"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(
        worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}}
    )
    monkeypatch.setattr(
        worker, "latest_ready_session", lambda source, now: date(2026, 12, 9)
    )
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--manual"])
    checked_symbols = []

    class FakeFetcher:
        def fetch_historical_data(self, symbol, **kwargs):
            checked_symbols.append(symbol)
            if not provider_healthy:
                raise ValueError(f"No data found for symbol: {symbol}")
            return pd.DataFrame({"Date": [pd.Timestamp("2026-12-09")]})

    class FakeRefresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            for index in range(12):
                kwargs["on_ticker_failed"](
                    f"WARRANT{index}", ValueError("No data found for symbol")
                )
            stopped = kwargs["cancel_event"].is_set()
            if not stopped:
                kwargs["on_ticker_refreshed"]("ORDINARY")
            return {
                "refreshed": 0 if stopped else 1,
                "failed": 12,
                "remaining_tickers": 1 if stopped else 0,
                "cancelled": stopped,
            }

        def close(self):
            pass

    monkeypatch.setattr(worker, "YFinanceFetcher", FakeFetcher)
    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == (0 if provider_healthy else 1)
    assert checked_symbols == (["AAPL", "MSFT"] if provider_healthy else ["AAPL"])
    output = capsys.readouterr()
    if provider_healthy:
        assert "Provider is healthy" in output.out
    else:
        assert "reference check failed" in output.err


def test_external_drive_disconnection_stops_refresh(tmp_path, monkeypatch, capsys):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "MSFT"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda source, now: date(2026, 12, 1))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--manual"])

    class FakeRefresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            failure = OSError(433, "A device which does not exist was specified")
            kwargs["on_ticker_failed"]("AAA", failure)
            assert kwargs["cancel_event"].is_set()
            return {"refreshed": 0, "failed": 1, "remaining_tickers": 99, "cancelled": True}

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == 5
    assert "External price storage disconnected" in capsys.readouterr().err


def test_probe_timeout_defers_refresh(tmp_path, monkeypatch):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "ROKU"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda source, now: date(2026, 11, 30))
    monkeypatch.setattr(worker, "PROBE_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--probe"])

    class SlowFetcher:
        def fetch_historical_data(self, symbol, **kwargs):
            time.sleep(0.1)

    monkeypatch.setattr(worker, "YFinanceFetcher", SlowFetcher)
    assert worker.main() == 4
    assert not (tmp_path / "logs/database-refresh-sessions.json").exists()


@pytest.mark.parametrize("recovers", [True, False])
def test_evening_waits_for_current_provider_bars(tmp_path, monkeypatch, capsys, recovers):
    worker = _load_worker()
    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        json.dumps({
            "sources": ["nasdaq"], "probe_symbols": ["AAPL", "ROKU"],
            "no_data_streak_limit": 12, "max_tickers_per_run": 100,
            "log_every_successes": 25, "keep_progress_entries": 100,
            "wake_settle_seconds": 30, "readiness_retry_seconds": 45,
            "readiness_attempts": 2,
        }), encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "etfs.db")}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda source, now: date(2026, 11, 30))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--complete", "--wait-ready"])
    calls = []
    monkeypatch.setattr(worker.clock_time, "sleep", lambda seconds: calls.append(("sleep", seconds)))

    class FakeFetcher:
        def fetch_historical_data(self, symbol, **kwargs):
            calls.append(symbol)
            if symbol == "AAPL" and (not recovers or calls.count("AAPL") == 1):
                raise ValueError("provider unavailable")
            return pd.DataFrame({"Date": [pd.Timestamp("2026-11-30")]})

    class FakeRefresher:
        def __init__(self, **kwargs):
            calls.append("refresh started")
            self.db = self

        def refresh_market_data(self, **kwargs):
            return {"refreshed": 1, "failed": 0, "remaining_tickers": 0}

        def close(self):
            pass

    monkeypatch.setattr(worker, "YFinanceFetcher", FakeFetcher)
    monkeypatch.setattr(worker, "MarketDataRefresher", FakeRefresher)
    assert worker.main() == (0 if recovers else 4)
    assert calls[:2] == [("sleep", 30), "AAPL"]
    assert calls[2:4] == [("sleep", 45), "AAPL"]
    assert ("refresh started" in calls) == recovers
    output = capsys.readouterr().out
    assert ("Wake readiness confirmed" in output) == recovers
    assert ("Wake readiness failed" in output) != recovers
    state_path = tmp_path / "logs/database-refresh-sessions.json"
    assert state_path.exists() == recovers


def test_recover_partial_session_before_checkpoint(tmp_path, monkeypatch):
    worker = _load_worker()
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import server_kronos_queue as queue
    from contextlib import closing

    (tmp_path / "config").mkdir()
    (tmp_path / "config/logon-refresh.json").write_text(
        (worker.ROOT / "config/logon-refresh.json").read_text()
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"etf_db": str(tmp_path / "db")}})
    monkeypatch.setattr(worker, "latest_ready_session", lambda *_: date(2026, 12, 18))
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--complete", "--sources", "nasdaq"])
    monkeypatch.setenv("STOCK_SCREENER_QUEUE_SESSION", "1")
    path = tmp_path / "queue.db"
    enqueue = queue.enqueue_session
    monkeypatch.setattr(queue, "enqueue_session", lambda *args: enqueue(*args, path=path))
    written = {"OTHER": "now"}

    class Refresher:
        def __init__(self, **kwargs):
            self.db = self

        def refresh_market_data(self, **kwargs):
            ticker = "AAA" if "AAA" not in written else "BBB"
            written[ticker] = "now"
            kwargs["on_ticker_refreshed"](ticker)
            return {"refreshed": 1, "failed": 0, "remaining_tickers": int(ticker == "AAA")}

        def get_session_write_times(self, session):
            return written

        def _load_tracked_tickers(self):
            return ["AAA", "BBB"]

        def close(self):
            pass

    monkeypatch.setattr(worker, "MarketDataRefresher", Refresher)
    assert worker.main() == 3
    assert not path.exists()
    assert worker.main() == 0
    with closing(queue.connect(path)) as db:
        assert db.execute("SELECT ticker FROM ticker_pending ORDER BY ticker").fetchall() == [
            ("AAA",), ("BBB",)
        ]
