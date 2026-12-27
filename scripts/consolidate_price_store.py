"""Consolidate the verified annual source Parquets into SQLite ticker history."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3

import pyarrow.parquet as pq

from ETF_screener.config_loader import get_paths


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STORE = ROOT / "data/parquet"
DEFAULT_DATABASE = ROOT / get_paths(validate_storage=False)["data"]["etf_db"]
NAME = re.compile(r"(\d{4})-([a-z0-9]+(?:-[a-z0-9]+)*)\.parquet\Z")
MARKETS = {
    "nasdaq_stocks": ROOT / "data/exports/nasdaq-stocks-only.json",
    "nasdaq_other": ROOT / "config/nasdaq.json",
    "xetra": ROOT / "config/xetra.json",
    "sweden": ROOT / "config/sweden.json",
    "custom": ROOT / "config/custom_ticker_list.json",
}
BAR_COLUMNS = ("open", "high", "low", "close", "volume", "dividends")


def open_database(path, *, read_only=False):
    uri = path.resolve().as_uri() + ("?mode=ro" if read_only else "")
    return sqlite3.connect(uri, uri=True, timeout=60)


def backup(live, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_database(live, read_only=True)) as source, closing(open_database(target)) as staging:
        source.backup(staging, pages=4096, sleep=0.1)


def symbols(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(data, dict) and "tickers" in data:
        data = data["tickers"]
    return {item.upper() for item in data}


def create_views(db, extra_universes):
    members = {universe: symbols(catalogue) for universe, catalogue in MARKETS.items()}
    members["nasdaq_other"] -= members["nasdaq_stocks"]
    for universe, tickers in extra_universes.items():
        members.setdefault(universe, set()).update(tickers)
    members["nasdaq_other"] -= members["nasdaq_stocks"]
    universe_names = tuple(members)
    db.execute("""CREATE TABLE IF NOT EXISTS price_universe_membership (
        ticker TEXT NOT NULL, universe TEXT NOT NULL, PRIMARY KEY (ticker, universe)
    ) WITHOUT ROWID""")
    db.execute("DELETE FROM price_universe_membership")
    db.executemany("INSERT INTO price_universe_membership VALUES (?, ?)", (
        (ticker, universe) for universe, tickers in members.items() for ticker in sorted(tickers)
    ))
    db.execute("INSERT OR IGNORE INTO price_universe_membership "
               "SELECT DISTINCT ticker, 'other' FROM etf_data "
               "WHERE ticker NOT IN (SELECT ticker FROM price_universe_membership WHERE universe <> 'custom')")
    db.execute("DROP VIEW IF EXISTS prices_by_year_and_universe")
    db.execute("""CREATE VIEW prices_by_year_and_universe AS
        SELECT CAST(substr(p.date, 1, 4) AS INTEGER) AS year, m.universe, p.*
        FROM etf_data AS p JOIN price_universe_membership AS m USING (ticker)""")
    years = db.execute("SELECT DISTINCT substr(date, 1, 4) FROM etf_data ORDER BY 1").fetchall()
    universes = sorted(set(universe_names) | {"other"})
    views = []
    for (year,) in years:
        if not (len(year) == 4 and year.isdigit()):
            raise ValueError(f"Invalid source year: {year!r}")
        for universe in universes:
            window = (f"p.date >= '{year}-01-01' AND p.date < '{int(year) + 1}-01-01' "
                      f"AND m.universe = '{universe}'")
            select = ("SELECT p.* FROM etf_data AS p JOIN price_universe_membership AS m USING (ticker) "
                      f"WHERE {window}")
            if not db.execute(f"{select} LIMIT 1").fetchone():
                continue
            name = f"prices_{year}_{universe}"
            db.execute(f"DROP VIEW IF EXISTS {name}")
            db.execute(f"CREATE VIEW {name} AS {select}")
            views.append(name)
    return views


def load_annual(db, file, columns, universe):
    stage_fields = ["ticker", "date", *columns]
    col_list = ", ".join(stage_fields)
    placeholders = ", ".join("?" for _ in stage_fields)
    db.execute("DELETE FROM parquet_price_stage")
    parquet = pq.ParquetFile(file)
    for record in parquet.iter_batches(columns=["Ticker", "Date", *columns.values()], batch_size=25_000):
        arrays = [column.to_pylist() for column in record.columns]
        dates = [value.date().isoformat() for value in arrays[1]]
        db.executemany(f"INSERT INTO parquet_price_stage ({col_list}) VALUES ({placeholders})",
                       zip(arrays[0], dates, *arrays[2:]))
    stage_count = db.execute("SELECT COUNT(*) FROM parquet_price_stage").fetchone()[0]
    if stage_count != parquet.metadata.num_rows:
        raise RuntimeError(f"Staged row count mismatch in {file.name}.")
    overlap = db.execute("SELECT COUNT(*) FROM parquet_price_stage AS s JOIN etf_data AS p USING(ticker,date)").fetchone()[0]
    conflict = " OR ".join(
        f"(p.{field} IS NOT NULL AND s.{field} IS NOT NULL AND p.{field} <> s.{field})"
        for field in BAR_COLUMNS
    )
    fields_json = ", ".join(f"'{field}', s.{field}" for field in columns)
    db.execute(
        "INSERT OR REPLACE INTO price_import_conflicts (ticker, date, source, parquet_values) "
        f"SELECT s.ticker, s.date, ?, json_object({fields_json}) "
        f"FROM parquet_price_stage AS s JOIN etf_data AS p USING(ticker,date) WHERE {conflict}",
        (file.name,),
    )
    conflicts = db.execute("SELECT changes()").fetchone()[0]
    # The existing SQLite candle has priority. Missing values are supplied
    # only when the two sources describe the same candle.
    assignments = ", ".join(
        f"{field}=CASE WHEN etf_data.{field} IS NOT NULL THEN etf_data.{field} "
        f"ELSE excluded.{field} END" for field in columns
    )
    incoming_conflict = conflict.replace("p.", "etf_data.").replace("s.", "excluded.")
    needs = " OR ".join(f"(etf_data.{field} IS NULL AND excluded.{field} IS NOT NULL)" for field in columns)
    db.execute(f"INSERT INTO etf_data ({col_list}) SELECT {col_list} FROM parquet_price_stage WHERE 1 "
               f"ON CONFLICT(ticker,date) DO UPDATE SET {assignments} "
               f"WHERE NOT ({incoming_conflict}) AND ({needs})")
    missing = db.execute(
        "SELECT COUNT(*) FROM parquet_price_stage AS s "
        "WHERE NOT EXISTS (SELECT 1 FROM etf_data AS p WHERE p.ticker=s.ticker AND p.date=s.date)"
    ).fetchone()[0]
    if missing:
        raise RuntimeError(f"{file.name} still has {missing:,} missing ticker-days.")
    members = {ticker for (ticker,) in db.execute("SELECT DISTINCT ticker FROM parquet_price_stage")}
    print(f"{file.name}: {stage_count - overlap:,} inserted, {conflicts:,} differing candles recorded.", flush=True)
    return stage_count - overlap, conflicts, universe, members


def consolidate(database, store, report):
    source = json.loads((store / "annual-source-manifest.json").read_text())
    entries = []
    columns = {name.lower(): name for name in source["source_columns"] if name != "Date"}
    for file in source["annual_files"]:
        match = NAME.fullmatch(file)
        if not match:
            raise ValueError(f"Invalid annual Parquet filename: {file}")
        entries.append((store / file, match[2].replace("-", "_")))
    if sum(pq.ParquetFile(path).metadata.num_rows for path, _ in entries) != source["source_rows"]:
        raise ValueError("The annual files disagree with the source manifest.")
    with closing(open_database(database)) as db:
        initial = db.execute("SELECT COUNT(*) FROM etf_data").fetchone()[0]
        names = {row[1] for row in db.execute("PRAGMA table_info(etf_data)")}
        with db:
            for column in columns.keys() - names:
                db.execute(f"ALTER TABLE etf_data ADD COLUMN {column} REAL")
            db.execute("""CREATE TABLE IF NOT EXISTS price_import_conflicts (
                ticker TEXT NOT NULL, date TEXT NOT NULL, source TEXT NOT NULL, parquet_values TEXT NOT NULL,
                PRIMARY KEY (ticker, date)
            ) WITHOUT ROWID""")
            sql_columns = ", ".join(f"{field} NUMERIC" for field in columns)
            db.execute("CREATE TEMP TABLE parquet_price_stage "
                       f"(ticker TEXT, date TEXT, {sql_columns}, PRIMARY KEY (ticker,date)) WITHOUT ROWID")
        inserted = conflicts = 0
        extra_universes = {}
        # Commit completed files so a restarted import can resume safely.
        for file, universe in entries:
            with db:
                new, differing, bucket, members = load_annual(db, file, columns, universe)
            inserted += new
            conflicts += differing
            extra_universes.setdefault(bucket, set()).update(members)
        with db:
            views = create_views(db, extra_universes)
        final = db.execute("SELECT COUNT(*) FROM etf_data").fetchone()[0]
        if final != initial + inserted:
            raise RuntimeError("The original and merged SQLite counts do not reconcile.")
        status = db.execute("PRAGMA quick_check").fetchone()[0]
        if status != "ok":
            raise RuntimeError(f"SQLite integrity check failed: {status}")
        summary = {
            "database": str(database), "source": str(store), "initial_database_rows": initial,
            "parquet_rows_checked": source["source_rows"], "inserted_rows": inserted,
            "database_rows": final, "different_parquet_candles_preserved": conflicts,
            "source_columns": source["source_columns"], "views": views,
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }
    report.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {final:,} rows and {len(views)} annual universe views.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--from-database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        parser.error("Use a new SQLite staging filename.")
    backup(args.from_database.resolve(), output)
    consolidate(output, args.store.resolve(), output.with_suffix(".json"))


if __name__ == "__main__":
    main()
