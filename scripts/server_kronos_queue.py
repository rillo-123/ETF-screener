"""Durable, serial scoring of refreshed and eligible individual tickers."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
QUEUE = ROOT / "data/kronos/scan-queue.sqlite3"
OUTPUT_ROOT = ROOT / "data/kronos/automated-runs"
RUN_ROOT = ROOT / "data/kronos/ticker-runs"
CONFIG = ROOT / "config/kronos-scan.json"
SOURCES = {"xetra", "sweden", "nasdaq"}
TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,14}$")


def connect(path: Path = QUEUE) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA busy_timeout=30000")
    db.execute(
        "CREATE TABLE IF NOT EXISTS ticker_pending ("
        "source TEXT NOT NULL, ticker TEXT NOT NULL, session TEXT NOT NULL, "
        "generation INTEGER NOT NULL, status TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "PRIMARY KEY(source, ticker))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS ticker_scores ("
        "source TEXT NOT NULL, session TEXT NOT NULL, ticker TEXT NOT NULL, "
        "row_json TEXT NOT NULL, updated_at TEXT NOT NULL, "
        "PRIMARY KEY(source, session, ticker))"
    )
    db.commit()
    return db


def enqueue_ticker(
    source: str, ticker: str, session: str, path: Path = QUEUE
) -> None:
    if source not in SOURCES or not TICKER.fullmatch(ticker):
        raise ValueError(f"Invalid Kronos ticker event: {source} {ticker}")
    try:
        date.fromisoformat(session)
    except ValueError as exc:
        raise ValueError(f"Invalid market session: {session}") from exc
    with closing(connect(path)) as db, db:
        db.execute(
            "INSERT INTO ticker_pending VALUES (?, ?, ?, 1, 'pending', ?) "
            "ON CONFLICT(source, ticker) DO UPDATE SET "
            "session=excluded.session, generation=generation+1, "
            "status='pending', updated_at=excluded.updated_at",
            (source, ticker, session, datetime.now(timezone.utc).isoformat()),
        )


def configured_prices() -> Path:
    from ETF_screener.config_loader import get_paths

    path = Path(get_paths()["data"]["parquet"])
    return path if path.is_absolute() else ROOT / path


def eligible_ticker(
    source: str, ticker: str, session: str, prices: Path, options: dict
) -> dict | None:
    from ETF_screener.kronos_candidates import eligible_refreshed_ticker

    return eligible_refreshed_ticker(
        source, ticker, session, prices, ROOT / "config", options
    )


def score_command(
    ticker: str, session: str, prices: Path, output: Path, options: dict
) -> list[str]:
    command = [
        str(ROOT / ".venv/bin/python"), "-u",
        str(ROOT / "scripts/kronos_target_research.py"), "score",
        "--tickers", ticker, "--start", session, "--end", session,
        "--prices", str(prices), "--output", str(output),
        "--device", "cpu",
    ]
    for key in ("profit_pct", "days", "paths", "lookback", "seed"):
        command.extend((f"--{key.replace('_', '-')}", str(options[key])))
    dslx_name = options.get("dslx_file")
    if dslx_name:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", dslx_name):
            raise ValueError("Invalid configured DSLX name")
        command.extend(("--dslx", str(ROOT / "strategies/dslx" / f"{dslx_name}.dslx")))
    return command


def read_score(output: Path, ticker: str, session: str) -> dict | None:
    with (output / "observations.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        return None
    if len(rows) != 1 or rows[0].get("ticker") != ticker:
        raise ValueError(f"Unexpected Kronos score rows for {ticker}")
    if rows[0].get("signal_date") != session:
        raise ValueError(f"Kronos scored {ticker} for a different market session")
    return rows[0]


def _number(value: object) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("-inf")


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _csv_text(rows: list[dict], fields: list[str]) -> str:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def publish_latest(db: sqlite3.Connection, source: str, options: dict) -> int:
    session = db.execute(
        "SELECT MAX(session) FROM ticker_scores WHERE source=?", (source,)
    ).fetchone()[0]
    if session is None:
        return 0
    rows = [
        json.loads(item[0]) for item in db.execute(
            "SELECT row_json FROM ticker_scores WHERE source=? AND session=?",
            (source, session),
        )
    ]
    ranking = "raw_score" if options.get("rank_by_raw_score", False) else "raw_profit_score"
    rows.sort(key=lambda row: (-_number(row.get(ranking)), row["ticker"]))
    limit = min(20, max(1, int(options.get("max_csv_tickers", 20))))
    published = rows[:limit]
    for rank, row in enumerate(published, 1):
        row["rank"] = str(rank)
    fields = list(dict.fromkeys(key for row in published for key in row))
    suffix = "" if source == "nasdaq" else f"-{source}"
    threshold = float(options.get("min_probability_of_profit_pct", 50)) / 100
    qualified = [
        row for row in published
        if "profit_probability" not in row
        or _number(row["profit_probability"]) >= threshold
    ]
    _write_atomic(OUTPUT_ROOT / f"latest{suffix}.csv", _csv_text(published, fields))
    _write_atomic(
        OUTPUT_ROOT / f"latest-qualified{suffix}.csv",
        _csv_text(qualified, fields),
    )
    _write_atomic(
        OUTPUT_ROOT / f"investing{suffix}.csv",
        _csv_text([{"Symbol": row["ticker"]} for row in published], ["Symbol"]),
    )
    _write_atomic(
        OUTPUT_ROOT / f"latest-summary{suffix}.json",
        json.dumps({
            "source": source, "session": session, "scored": len(rows),
            "published": len(published), "max_csv_tickers": limit,
        }, indent=2) + "\n",
    )
    return len(published)


def run_next(db: sqlite3.Connection) -> bool:
    row = db.execute(
        "SELECT source, ticker, session, generation FROM ticker_pending "
        "WHERE status='pending' ORDER BY updated_at, source, ticker LIMIT 1"
    ).fetchone()
    if row is None:
        return False
    source, ticker, session, generation = row
    with db:
        claimed = db.execute(
            "UPDATE ticker_pending SET status='running' "
            "WHERE source=? AND ticker=? AND generation=? AND status='pending'",
            (source, ticker, generation),
        ).rowcount
    if not claimed:
        return True
    try:
        options = json.loads(CONFIG.read_text(encoding="utf-8"))
        if options.get("enabled") is False:
            raise RuntimeError("Kronos scan is disabled")
        prices = configured_prices()
        metrics = eligible_ticker(source, ticker, session, prices, options)
        if metrics is None:
            with db:
                db.execute(
                    "DELETE FROM ticker_pending WHERE source=? AND ticker=? "
                    "AND generation=?",
                    (source, ticker, generation),
                )
            print(f"Skipped {source} {ticker}: stale or below candidate filters.", flush=True)
            return True
        parent = RUN_ROOT / source / session
        parent.mkdir(parents=True, exist_ok=True)
        output = parent / f"{ticker}-{uuid4().hex[:8]}"
        print(f"Scoring {source} {ticker} for {session}.", flush=True)
        command = score_command(ticker, session, prices, output, options)
        code = subprocess.run(command, cwd=ROOT, check=False).returncode
        if code:
            raise RuntimeError(f"Kronos exited with code {code}")
        score = read_score(output, ticker, session)
        if score is not None:
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO ticker_scores VALUES (?, ?, ?, ?, ?)",
                    (source, session, ticker, json.dumps(score),
                     datetime.now(timezone.utc).isoformat()),
                )
            count = publish_latest(db, source, options)
            print(f"Published {source} top {count} after scoring {ticker}.", flush=True)
        with db:
            db.execute(
                "DELETE FROM ticker_pending WHERE source=? AND ticker=? "
                "AND generation=?",
                (source, ticker, generation),
            )
    except Exception as exc:
        with db:
            db.execute(
                "UPDATE ticker_pending SET status='pending' "
                "WHERE source=? AND ticker=? AND generation=? AND status='running'",
                (source, ticker, generation),
            )
        print(f"Kronos {source} {ticker} failed: {exc}; retrying in five minutes.", flush=True)
        time.sleep(300)
    return True


def main() -> None:
    with closing(connect()) as db:
        with db:
            db.execute("UPDATE ticker_pending SET status='pending' WHERE status='running'")
        print("Serial per-ticker Kronos worker started.", flush=True)
        while True:
            if not run_next(db):
                time.sleep(1)


if __name__ == "__main__":
    main()
