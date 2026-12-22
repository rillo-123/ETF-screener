import json
import sqlite3
from contextlib import closing

from ETF_screener.kronos_run_archive import (
    archive_and_remove,
    archive_path,
    restore_run,
    run_artifacts,
)


def test_archive_keeps_queryable_rows_and_exact_artifacts(tmp_path):
    root = tmp_path / "automated-runs"
    run = root / "20261216-193742-df476bc4"
    run.mkdir(parents=True)
    originals = {
        "summary.json": json.dumps({
            "scored": 2, "published": 1,
            "parameters": {"universe": "nasdaq"},
            "candidate_selection": {"newest_market_date": "2026-12-15"},
        }).encode(),
        "observations.csv": b"rank,ticker,signal_date,raw_score,profit_probability\n1,AAPL,2026-12-15,0.5,0.7\n",
        "qualified.csv": b"ticker\nAAPL\n",
        "valuation-snapshot.json": b'{"AAPL": "example"}',
    }
    for name, content in originals.items():
        (run / name).write_bytes(content)

    archive_and_remove(run, root)
    assert not run.exists()
    database = archive_path(root)
    assert run_artifacts(database, run.name) == originals
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT market, published FROM runs").fetchone() == (
            "nasdaq", 1,
        )
        assert connection.execute(
            "SELECT ticker, raw_score FROM observations"
        ).fetchone() == ("AAPL", 0.5)

    restored = tmp_path / "restored" / run.name
    restore_run(database, run.name, restored)
    assert {path.name: path.read_bytes() for path in restored.iterdir()} == originals


def test_conflicts_and_unexpected_files_keep_originals(tmp_path):
    import pytest
    from ETF_screener.kronos_run_archive import archive_run

    run = tmp_path / "runs" / "same"
    run.mkdir(parents=True)
    database = archive_path(run.parent)
    (run / "summary.json").write_text('{"scored":1}')
    csv = run / "observations.csv"
    csv.write_bytes(b"ticker\nAAA\n")
    archive_run(run, database)
    archive_run(run, database)
    csv.write_bytes(b"ticker\nBBB\n")
    with pytest.raises(ValueError, match="conflict"):
        archive_and_remove(run, run.parent)
    assert run_artifacts(database, "same")["observations.csv"] == b"ticker\nAAA\n"
    assert csv.read_bytes() == b"ticker\nBBB\n"
    (run / "notes.txt").write_text("keep")
    with pytest.raises(ValueError, match="Unexpected"):
        archive_and_remove(run, run.parent)
    assert (run / "notes.txt").exists()
