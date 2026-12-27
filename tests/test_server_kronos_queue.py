"""Per-ticker refresh events lead to serial, bounded Kronos publication."""

import csv
import importlib.util
import json
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/server_kronos_queue.py"
SPEC = importlib.util.spec_from_file_location("server_kronos_queue", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
queue = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(queue)


@pytest.fixture(autouse=True)
def enabled_test_config(tmp_path, monkeypatch):
    options = json.loads(queue.CONFIG.read_text(encoding="utf-8"))
    options["enabled"] = True
    config = tmp_path / "kronos-scan.json"
    config.write_text(json.dumps(options), encoding="utf-8")
    monkeypatch.setattr(queue, "CONFIG", config)


class KronosQueueTests(unittest.TestCase):
    def test_refreshed_ticker_events_coalesce(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "queue.db"
            queue.enqueue_ticker("nasdaq", "AAPL", "2026-12-18", path)
            queue.enqueue_ticker("nasdaq", "AAPL", "2026-12-18", path)
            with closing(queue.connect(path)) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT ticker, generation, status FROM ticker_pending"
                    ).fetchone(),
                    ("AAPL", 2, "pending"),
                )

    def test_ineligible_ticker_never_starts_kronos(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "queue.db"
            queue.enqueue_ticker("nasdaq", "AAPL", "2026-12-18", path)
            with closing(queue.connect(path)) as db:
                with (
                    patch.object(queue, "CONFIG", Path(temporary) / "config.json"),
                    patch.object(queue, "configured_price_db", return_value=Path(temporary)),
                    patch.object(queue, "eligible_ticker", return_value=None),
                    patch.object(queue.subprocess, "run") as run,
                ):
                    queue.CONFIG.write_text('{"enabled": true}', encoding="utf-8")
                    self.assertTrue(queue.run_next(db))
                run.assert_not_called()
                self.assertIsNone(db.execute("SELECT 1 FROM ticker_pending").fetchone())

    def test_new_event_during_score_remains_pending(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "queue.db"
            config = root / "config.json"
            config.write_text(json.dumps({
                "enabled": True, "profit_pct": 15, "days": 30, "paths": 8,
                "lookback": 256, "seed": 7, "max_csv_tickers": 20,
            }), encoding="utf-8")
            queue.enqueue_ticker("xetra", "SAP", "2026-12-18", path)

            def finish_score(command, **kwargs):
                self.assertEqual(Path(command[command.index("--prices") + 1]), root)
                output = Path(command[command.index("--output") + 1])
                output.mkdir()
                (output / "observations.csv").write_text(
                    "rank,ticker,signal_date,raw_score,raw_profit_score\n"
                    "1,SAP,2026-12-18,0.5,0.4\n", encoding="utf-8"
                )
                queue.enqueue_ticker("xetra", "SAP", "2026-12-18", path)
                return subprocess.CompletedProcess(command, 0)

            with closing(queue.connect(path)) as db:
                with (
                    patch.object(queue, "CONFIG", config),
                    patch.object(queue, "ROOT", root),
                    patch.object(queue, "OUTPUT_ROOT", root / "published"),
                    patch.object(queue, "RUN_ROOT", root / "runs"),
                    patch.object(queue, "configured_price_db", return_value=root),
                    patch.object(queue, "eligible_ticker", return_value={"latest_date": "2026-12-18"}),
                    patch.object(queue, "scoring_prices", return_value=nullcontext(root)),
                    patch.object(queue.subprocess, "run", side_effect=finish_score),
                ):
                    queue.run_next(db)
                self.assertEqual(
                    db.execute(
                        "SELECT generation, status FROM ticker_pending"
                    ).fetchone(),
                    (2, "pending"),
                )
                self.assertFalse((root / "published/latest-xetra.csv").exists())
                self.assertIsNone(db.execute("SELECT 1 FROM ticker_scores").fetchone())

    def test_latest_csv_has_at_most_twenty_current_session_tickers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with closing(queue.connect(root / "queue.db")) as db:
                with db:
                    for index in range(25):
                        ticker = f"A{index:02}"
                        db.execute(
                            "INSERT INTO ticker_scores VALUES (?, ?, ?, ?, ?)",
                            ("nasdaq", "2026-12-18", ticker, json.dumps({
                                "ticker": ticker, "signal_date": "2026-12-18",
                                "raw_score": str(index / 100),
                            }), "now"),
                        )
                    db.execute(
                        "INSERT INTO ticker_scores VALUES (?, ?, ?, ?, ?)",
                        ("nasdaq", "2026-12-17", "OLD", json.dumps({
                            "ticker": "OLD", "signal_date": "2026-12-17",
                            "raw_score": "1.0",
                        }), "now"),
                    )
                with patch.object(queue, "OUTPUT_ROOT", root / "published"):
                    self.assertEqual(queue.publish_latest(db, "nasdaq", {
                        "rank_by_raw_score": True, "max_csv_tickers": 100,
                    }), 20)
                with (root / "published/latest.csv").open(newline="") as handle:
                    rows = list(csv.DictReader(handle))
                self.assertEqual(len(rows), 20)
                self.assertEqual(rows[0]["ticker"], "A24")
                self.assertNotIn("OLD", [row["ticker"] for row in rows])


if __name__ == "__main__":
    unittest.main()


def test_retry_does_not_block_next_ticker(tmp_path, monkeypatch):
    path = tmp_path / "queue.db"
    for ticker in ("AAA", "BBB"):
        queue.enqueue_ticker("nasdaq", ticker, "2026-12-18", path)
    monkeypatch.setattr(queue, "configured_price_db", lambda: tmp_path)
    checked = []

    def eligible(source, ticker, *args):
        checked.append(ticker)
        if ticker == "AAA":
            raise ValueError("unreadable price data")

    monkeypatch.setattr(queue, "eligible_ticker", eligible)
    with closing(queue.connect(path)) as db:
        assert queue.run_next(db)
        assert queue.run_next(db)
        assert not queue.run_next(db)
        assert checked == ["AAA", "BBB"]
        assert db.execute("SELECT ticker, status FROM ticker_pending").fetchall() == [("AAA", "pending")]


def test_session_recovery_qualification_and_withdrawal(tmp_path, monkeypatch):
    path = tmp_path / "queue.db"
    monkeypatch.setattr(queue, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(queue, "configured_price_db", lambda: tmp_path)
    monkeypatch.setattr(queue, "eligible_ticker", lambda *args: None)
    queue.enqueue_session("nasdaq", "2026-12-18", ["AAA"], path)
    queue.enqueue_session("nasdaq", "2026-12-17", ["OLD"], path)
    with closing(queue.connect(path)) as db:
        with db:
            db.execute("INSERT INTO ticker_scores VALUES (?, ?, ?, ?, ?)",
                       ("nasdaq", "2026-12-18", "AAA", '{"ticker":"AAA","raw_score":0.8}', "now"))
        assert queue.run_next(db)
        assert "AAA" in (tmp_path / "latest.csv").read_text()
        assert "AAA" not in (tmp_path / "latest-qualified.csv").read_text()
        assert queue.run_next(db)
        assert "AAA" not in (tmp_path / "latest.csv").read_text()
        assert not queue.run_next(db)
        queue.enqueue_session("nasdaq", "2026-12-21", [], path)
        assert queue.run_next(db)
        summary = json.loads((tmp_path / "latest-summary.json").read_text())
        assert (summary["session"], summary["published"]) == ("2026-12-21", 0)


def test_outgoing_latest_csv_is_archived_before_overwrite(tmp_path, monkeypatch):
    root = tmp_path / "automated-runs"
    root.mkdir()
    monkeypatch.setattr(queue, "OUTPUT_ROOT", root)
    latest = root / "latest.csv"
    original = b"rank,ticker,signal_date\r\n1,BEAM,2026-12-18\r\n"
    latest.write_bytes(original)
    queue_path = tmp_path / "queue.db"
    queue.enqueue_session("nasdaq", "2026-12-21", [], queue_path)
    with closing(queue.connect(queue_path)) as db:
        with patch.object(queue, "_write_atomic", side_effect=OSError("interrupted write")):
            with pytest.raises(OSError, match="interrupted write"):
                queue.publish_latest(db, "nasdaq", {})
        assert latest.read_bytes() == original
        with closing(sqlite3.connect(tmp_path / "automated-runs.sqlite3")) as archive:
            query = "SELECT filename, session, content FROM published_csv_snapshots"
            assert archive.execute(query).fetchall() == [("latest.csv", "2026-12-18", original)]
            assert queue.publish_latest(db, "nasdaq", {}) == 0
            assert latest.read_bytes() != original
            assert archive.execute(query).fetchall() == [("latest.csv", "2026-12-18", original)]


def test_restart_resumes_running_ticker_and_publishes(tmp_path, monkeypatch):
    path = tmp_path / "queue.db"
    queue.enqueue_session("xetra", "2026-12-18", ["AAA"], path)
    with closing(queue.connect(path)) as db, db:
        db.execute("UPDATE ticker_pending SET status='running'")
    monkeypatch.setattr(queue, "OUTPUT_ROOT", tmp_path)
    monkeypatch.setattr(queue, "RUN_ROOT", tmp_path / "ticker-runs")
    monkeypatch.setattr(queue, "configured_price_db", lambda: tmp_path)
    monkeypatch.setattr(queue, "eligible_ticker", lambda *args: {"latest_date": "2026-12-18"})
    monkeypatch.setattr(queue, "scoring_prices", lambda *args: nullcontext(tmp_path))

    def score(command, **kwargs):
        output = Path(command[command.index("--output") + 1])
        output.mkdir()
        (output / "observations.csv").write_text(
            "ticker,signal_date,raw_score,profit_probability\nAAA,2026-12-18,0.6,0.7\n"
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(queue.subprocess, "run", score)
    with closing(queue.connect(path)) as db:
        queue.recover_interrupted(db)
        assert queue.run_next(db)
        assert queue.run_next(db)
        assert not queue.run_next(db)
        assert "AAA" in (tmp_path / "latest-qualified-xetra.csv").read_text()


def test_total_csv_ranks_twenty_unique_tickers_across_latest_market_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(queue, "OUTPUT_ROOT", tmp_path)
    with closing(queue.connect(tmp_path / "queue.db")) as db:
        scores = [
            ("nasdaq", "2026-12-21", f"N{index:02}", index / 100)
            for index in range(25)
        ] + [
            ("nasdaq", "2026-12-18", "STALE", 1.0),
            ("xetra", "2026-12-22", "N24", 0.95),
            ("xetra", "2026-12-22", "X1", 0.90),
            ("sweden", "2026-12-21", "S1", 0.80),
            ("sweden", "2026-12-21", "S2", 0.70),
        ]
        with db:
            db.executemany("INSERT INTO ticker_scores VALUES (?, ?, ?, ?, 'now')", [
                (market, date, ticker, json.dumps({"ticker": ticker, "raw_score": score}))
                for market, date, ticker, score in scores
            ])
            db.execute("INSERT INTO market_sessions VALUES ('sweden', '2026-12-22', 0)")
        assert queue.publish_latest(db, "nasdaq", {
            "rank_by_raw_score": True, "max_csv_tickers": 5,
        }) == 5

    with (tmp_path / "latest-total.csv").open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    tickers = [row["ticker"] for row in rows]
    assert len(set(tickers)) == len(tickers) == 20
    assert tickers[:2] == ["N24", "X1"]
    assert rows[0]["universe"] == "xetra"
    assert rows[0]["signal_date"] == "2026-12-22"
    assert rows[2]["signal_date"] == "2026-12-21"
    assert [int(row["rank"]) for row in rows] == list(range(1, 21))
    assert {"STALE", "S1", "S2"}.isdisjoint(tickers)


def test_total_falls_back_to_labelled_scores_until_fresh_rows_arrive(tmp_path, monkeypatch):
    monkeypatch.setattr(queue, "OUTPUT_ROOT", tmp_path)
    with closing(queue.connect(tmp_path / "queue.sqlite3")) as db:
        with db:
            db.execute("INSERT INTO market_sessions VALUES ('nasdaq', '2026-12-22', 0)")
            db.execute("INSERT INTO ticker_scores VALUES (?, ?, ?, ?, 'now')",
                       ("nasdaq", "2026-12-21", "AAA", '{"ticker":"AAA","raw_score":0.8}'))
        assert queue.publish_total(db, {}) == 1
        with (tmp_path / "latest-total.csv").open(newline="") as handle:
            row = next(csv.DictReader(handle))
        assert (row["signal_date"], row["stale"]) == ("2026-12-21", "True")
        with db:
            db.execute("INSERT INTO ticker_scores VALUES (?, ?, ?, ?, 'now')",
                       ("nasdaq", "2026-12-22", "BBB", '{"ticker":"BBB","raw_score":0.2}'))
        assert queue.publish_total(db, {}) == 1
        with (tmp_path / "latest-total.csv").open(newline="") as handle:
            row = next(csv.DictReader(handle))
        assert (row["ticker"], row["stale"]) == ("BBB", "False")
