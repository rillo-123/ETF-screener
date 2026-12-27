"""Activate a verified SQLite price snapshot while price services are stopped."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import stat

from consolidate_price_store import DEFAULT_DATABASE, DEFAULT_STORE, ROOT, open_database


def identifier(value):
    return '"' + value.replace('"', '""') + '"'


def validate_live_changes(live, staged, report):
    with closing(open_database(live, read_only=True)) as db:
        db.execute("ATTACH DATABASE ? AS staged", (staged.resolve().as_uri() + "?mode=ro",))
        if db.execute("SELECT COUNT(*) FROM staged.etf_data").fetchone()[0] != report["database_rows"]:
            raise RuntimeError("The staged database no longer matches its verification report.")
        columns = [identifier(row[1]) for row in db.execute("PRAGMA main.table_info(etf_data)")]
        present = " OR ".join(f"(a.{column} IS NOT NULL AND a.{column} IS NOT b.{column})" for column in columns)
        if db.execute("SELECT 1 FROM main.etf_data AS a LEFT JOIN staged.etf_data AS b USING (id) "
                      f"WHERE b.id IS NULL OR {present} LIMIT 1").fetchone():
            raise RuntimeError("Live ticker data changed after the staging copy. Rebuild the stage before cutover.")
        tables = db.execute(
            "SELECT name FROM main.sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name <> 'etf_data'"
        ).fetchall()
        for (name,) in tables:
            table = identifier(name)
            forward = f"SELECT * FROM main.{table} EXCEPT SELECT * FROM staged.{table} LIMIT 1"
            reverse = f"SELECT * FROM staged.{table} EXCEPT SELECT * FROM main.{table} LIMIT 1"
            if db.execute(forward).fetchone() or db.execute(reverse).fetchone():
                raise RuntimeError(f"Live table {name} changed after staging. Rebuild before cutover.")
    print("Verified that the staged database preserves the current live database.", flush=True)


def checkpoint(file):
    with closing(open_database(file)) as db:
        busy, _, _ = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            raise RuntimeError(f"{file.name} is still in use.")
    wal = Path(str(file) + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise RuntimeError(f"{wal.name} still contains uncheckpointed data.")


def activate(stage, live, store, config):
    report = json.loads(stage.with_suffix(".json").read_text())
    if not stage.is_file() or not report["views"]:
        raise ValueError("A verified staging database is required.")
    validate_live_changes(live, stage, report)
    checkpoint(live)
    checkpoint(stage)
    suffix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rollback = store.parent / f"price-storage-rollback-{suffix}"
    rollback.mkdir()
    original_config = rollback / config.name
    shutil.copy2(config, original_config)
    settings = json.loads(original_config.read_text())
    if settings.get("storage_mode") != "local":
        raise RuntimeError("The SQLite activation targets this installation's local price store.")
    settings.update(sqlite_price_store=True, write_parquet_in_local_mode=False)
    replacement = config.with_suffix(".cutover-tmp")
    replacement.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    stage.chmod(stat.S_IMODE(live.stat().st_mode))
    old_sources = [live, Path(str(live) + "-wal"), Path(str(live) + "-shm"), store]
    moved = []
    installed = False
    try:
        for original in old_sources:
            if original.exists():
                destination = rollback / original.name
                original.replace(destination)
                moved.append((original, destination))
        stage.replace(live)
        installed = True
        store.mkdir()
        replacement.replace(config)
        with closing(open_database(live, read_only=True)) as db:
            if db.execute(f"SELECT 1 FROM {report['views'][-1]} LIMIT 1").fetchone() is None:
                raise RuntimeError("The promoted database did not expose the annual universe view.")
    except Exception:
        if installed:
            live.replace(stage)
        if store.is_dir() and not any(store.iterdir()):
            store.rmdir()
        for original, destination in reversed(moved):
            destination.replace(original)
        shutil.copy2(original_config, config)
        raise
    finally:
        replacement.unlink(missing_ok=True)
    layout = live.parent / "price-store-layout.json"
    layout.write_text(json.dumps({**report, "database": str(live), "rollback_copy": str(rollback)},
                                 indent=2) + "\n", encoding="utf-8")
    print(f"SQLite price storage is active at {live}. Rollback material: {rollback}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--live", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE)
    parser.add_argument("--config", type=Path, default=ROOT / "config/paths.local.json")
    args = parser.parse_args()
    activate(args.stage.resolve(), args.live.resolve(), args.store.resolve(), args.config.resolve())


if __name__ == "__main__":
    main()
