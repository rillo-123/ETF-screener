"""Per-ticker refresh events lead to serial, bounded Kronos publication."""

import csv
import importlib.util
import json
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/server_kronos_queue.py"
SPEC = importlib.util.spec_from_file_location("server_kronos_queue", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
queue = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(queue)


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
                    patch.object(queue, "configured_prices", return_value=Path(temporary)),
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
                    patch.object(queue, "configured_prices", return_value=root),
                    patch.object(queue, "eligible_ticker", return_value={"latest_date": "2026-12-18"}),
                    patch.object(queue.subprocess, "run", side_effect=finish_score),
                ):
                    queue.run_next(db)
                self.assertEqual(
                    db.execute(
                        "SELECT generation, status FROM ticker_pending"
                    ).fetchone(),
                    (2, "pending"),
                )
                self.assertTrue((root / "published/latest-xetra.csv").is_file())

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
