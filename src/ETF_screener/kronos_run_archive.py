"""SQLite archive for completed automated Kronos scan artifacts."""

from __future__ import annotations

import csv
from contextlib import closing, contextmanager
import io
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


ARTIFACT_NAMES = (
    "summary.json",
    "observations.csv",
    "qualified.csv",
    "investing.csv",
    "valuation-snapshot.json",
)


def archive_path(output_root: Path) -> Path:
    return output_root.parent / f"{output_root.name}.sqlite3"


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30)
    connection.execute("PRAGMA busy_timeout = 30000")
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            run_id TEXT PRIMARY KEY,
            completed_at_utc TEXT NOT NULL,
            market TEXT,
            newest_market_date TEXT,
            scored INTEGER,
            published INTEGER,
            summary_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS observations (
            run_id TEXT NOT NULL REFERENCES runs(run_id),
            row_number INTEGER NOT NULL,
            ticker TEXT,
            signal_date TEXT,
            rank INTEGER,
            raw_score REAL,
            profit_probability REAL,
            row_json TEXT NOT NULL,
            PRIMARY KEY (run_id, row_number)
        );
        CREATE INDEX IF NOT EXISTS idx_automated_observations_ticker
            ON observations(ticker);
        CREATE TABLE IF NOT EXISTS artifacts (
            run_id TEXT NOT NULL REFERENCES runs(run_id),
            name TEXT NOT NULL,
            content BLOB NOT NULL,
            PRIMARY KEY (run_id, name)
        );
        CREATE TABLE IF NOT EXISTS published_csv_snapshots (
            filename TEXT NOT NULL,
            session TEXT,
            published_at_utc TEXT NOT NULL,
            modified_ns INTEGER NOT NULL,
            content BLOB NOT NULL,
            UNIQUE (filename, modified_ns, content)
        );
        CREATE INDEX IF NOT EXISTS idx_published_csv_session
            ON published_csv_snapshots(filename, session, modified_ns DESC);
    """)
    return connection


def archive_published_csv(path: Path, summary_path: Path) -> None:
    """Commit an exact copy of the current ranking before its replacement."""
    try:
        with path.open("rb") as file:
            content = file.read()
            modified_ns = os.fstat(file.fileno()).st_mtime_ns
    except FileNotFoundError:
        return

    rows = csv.DictReader(io.StringIO(content.decode("utf-8-sig", errors="replace")))
    session = max((row["signal_date"] for row in rows if row.get("signal_date")), default=None)
    if session is None:
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            summary = {}
        session = summary.get("session") or (summary.get("candidate_selection") or {}).get(
            "newest_market_date"
        )

    published_at = datetime.fromtimestamp(modified_ns / 1_000_000_000, timezone.utc)
    with closing(_connect(archive_path(path.parent))) as connection, connection:
        connection.execute(
            """INSERT INTO published_csv_snapshots
               (filename, session, published_at_utc, modified_ns, content)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(filename, modified_ns, content) DO NOTHING""",
            (path.name, session, published_at.isoformat(), modified_ns, content),
        )


@contextmanager
def preserve_published_csv(path: Path, summary_path: Path):
    """Serialize archiving and replacing a published ranking."""
    from ETF_screener.kronos_history import lock_kronos_file

    path.parent.mkdir(parents=True, exist_ok=True)
    with lock_kronos_file(path):
        archive_published_csv(path, summary_path)
        yield


def _number(value: str | None, kind: type[int] | type[float]):
    try:
        return kind(value) if value not in (None, "") else None
    except ValueError:
        return None


def validate_run(directory: Path, database: Path):
    if directory.is_symlink() or any(
        item.is_symlink() or not item.is_file() or item.name not in ARTIFACT_NAMES
        for item in directory.iterdir()
    ):
        raise ValueError(f"Unexpected run contents: {directory}")
    files = {
        name: (directory / name).read_bytes()
        for name in ARTIFACT_NAMES
        if (directory / name).is_file()
    }
    if "summary.json" not in files or "observations.csv" not in files:
        raise ValueError(f"Incomplete Kronos run: {directory}")
    summary = json.loads(files["summary.json"].decode("utf-8"))
    rows = list(csv.DictReader(io.StringIO(files["observations.csv"].decode("utf-8-sig"))))
    expected = summary.get("published", summary.get("scored"))
    if expected is not None and int(expected) != len(rows):
        raise ValueError(f"Kronos run count mismatch: {directory}")
    existing = run_artifacts(database, directory.name)
    if existing and existing != files:
        raise ValueError(f"Archive conflict for {directory.name}")
    return files, summary, rows


def archive_run(directory: Path, database: Path) -> None:
    """Store a run once. Repeating an identical import is safe."""
    files, summary, rows = validate_run(directory, database)
    completed_at = datetime.fromtimestamp(
        (directory / "summary.json").stat().st_mtime, timezone.utc
    ).isoformat()
    selection = summary.get("candidate_selection") or {}
    parameters = summary.get("parameters") or {}
    with closing(_connect(database)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM runs WHERE run_id=?", (directory.name,)).fetchone():
            saved = dict(connection.execute(
                "SELECT name, content FROM artifacts WHERE run_id=?", (directory.name,)
            ))
            if saved != files:
                raise ValueError(f"Archive conflict for {directory.name}")
            return
        connection.execute(
            """INSERT INTO runs
               (run_id, completed_at_utc, market, newest_market_date,
                scored, published, summary_json)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                directory.name, completed_at, parameters.get("universe"),
                selection.get("newest_market_date"), summary.get("scored"),
                len(rows), files["summary.json"].decode("utf-8"),
            ),
        )
        connection.executemany(
            """INSERT INTO observations
               (run_id, row_number, ticker, signal_date, rank, raw_score,
                profit_probability, row_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    directory.name, index, row.get("ticker"), row.get("signal_date"),
                    _number(row.get("rank"), int), _number(row.get("raw_score"), float),
                    _number(row.get("profit_probability"), float), json.dumps(row),
                )
                for index, row in enumerate(rows, start=1)
            ],
        )
        connection.executemany(
            "INSERT INTO artifacts (run_id, name, content) VALUES (?, ?, ?)",
            [(directory.name, name, content) for name, content in files.items()],
        )


def run_artifacts(database: Path, run_id: str) -> dict[str, bytes]:
    if not database.is_file():
        return {}
    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(
            "SELECT name, content FROM artifacts WHERE run_id = ?", (run_id,)
        ).fetchall()
    return {name: content for name, content in rows}


def archived_runs(database: Path, limit: int = -1) -> list[dict]:
    """List saved run summaries without unpacking their artifacts."""
    if not database.is_file():
        return []
    with closing(sqlite3.connect(database)) as connection:
        rows = connection.execute(
            "SELECT run_id, completed_at_utc, summary_json FROM runs "
            "ORDER BY completed_at_utc DESC LIMIT ?", (limit,)
        ).fetchall()
    return [
        {"run_id": run_id, "created_at": completed_at, "summary": json.loads(summary)}
        for run_id, completed_at, summary in rows
    ]


def archive_and_remove(directory: Path, output_root: Path) -> None:
    """Remove a run folder only after every artifact round-trips through SQLite."""
    root = output_root.resolve()
    target = directory.resolve()
    if directory.is_symlink() or target.parent != root or not target.is_dir():
        raise ValueError(f"Run directory is outside automated runs: {directory}")
    if any(path.is_dir() for path in target.iterdir()):
        raise ValueError(f"Run directory contains nested folders: {directory}")
    database = archive_path(output_root)
    archive_run(target, database)
    saved = run_artifacts(database, target.name)
    originals = {path.name: path.read_bytes() for path in target.iterdir() if path.is_file()}
    if saved != originals:
        raise ValueError(f"Kronos archive verification failed: {directory}")
    # Never recursively remove files that arrived after verification.
    for name in saved:
        (target / name).unlink()
    target.rmdir()


def restore_run(database: Path, run_id: str, directory: Path) -> None:
    files = run_artifacts(database, run_id)
    if not files:
        raise FileNotFoundError(f"Kronos run not found in archive: {run_id}")
    if not files.keys() <= set(ARTIFACT_NAMES):
        raise ValueError("Unexpected archived filename")
    directory.mkdir(parents=True)
    for name, content in files.items():
        (directory / name).write_bytes(content)
