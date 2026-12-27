"""Publish year-and-universe SQLite snapshots for browsing on SMB."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from consolidate_price_store import DEFAULT_DATABASE, backup, open_database


ANNUAL_VIEW = re.compile(r"prices_(\d{4})_([a-z0-9]+(?:_[a-z0-9]+)*)\Z")
UNIVERSE_LABELS = {
    "nasdaq_other": "nasdaq-other-securities",
    "custom": "custom-ticker-list",
    "other": "uncategorized-tickers",
}
UNIVERSE_DESCRIPTIONS = {
    "nasdaq_stocks": "Nasdaq common and ordinary share listings.",
    "nasdaq_other": "Nasdaq securities outside the common and ordinary share list, including funds and other issue types.",
    "xetra": "Securities in the configured Xetra universe.",
    "sweden": "Securities in the configured Swedish market universe.",
    "custom": "Securities in the user-defined ticker list. These may also appear in market files.",
    "other": "Tickers present in the database with no assignment to a configured market universe.",
}


def snapshot_identity(view):
    year, universe = ANNUAL_VIEW.fullmatch(view).groups()
    label = UNIVERSE_LABELS.get(universe, universe.replace("_", "-"))
    filename = f"{year}-{label}.sqlite"
    description = UNIVERSE_DESCRIPTIONS.get(universe, f"Securities in the configured {label} universe.")
    return filename, {"year": int(year), "universe": label, "description": description}


def export_annual(database, output):
    output.mkdir(parents=True, exist_ok=True)
    captured = datetime.now(timezone.utc).isoformat()
    manifest = {"source_database": str(database), "captured_at": captured, "files": {}}
    with TemporaryDirectory(prefix=".annual-sqlite-", dir=output) as temp:
        staging = Path(temp)
        snapshot = staging / "source.db"
        backup(database, snapshot)
        with closing(open_database(snapshot, read_only=True)) as source:
            names = [name for (name,) in source.execute(
                "SELECT name FROM sqlite_schema WHERE type='view' ORDER BY name"
            ) if ANNUAL_VIEW.fullmatch(name)]
        if not names:
            raise RuntimeError("The live database has no annual universe views.")
        for view in names:
            name, identity = snapshot_identity(view)
            year = identity["year"]
            file = staging / name
            with closing(open_database(file)) as db:
                db.execute("ATTACH DATABASE ? AS source", (snapshot.as_uri() + "?mode=ro",))
                with db:
                    db.execute(f"CREATE TABLE prices AS SELECT * FROM source.{view} ORDER BY date, ticker")
                    db.execute("CREATE UNIQUE INDEX prices_ticker_date ON prices(ticker, date)")
                    rows, first, last = db.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM prices").fetchone()
                    expected = db.execute(f"SELECT COUNT(*) FROM source.{view}").fetchone()[0]
                    if rows != expected or str(first)[:4] != str(year) or str(last)[:4] != str(year):
                        raise RuntimeError(f"{file.name} does not match the source view.")
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError(f"{file.name} did not pass SQLite's integrity check.")
            file.chmod(0o444)
            manifest["files"][file.name] = {
                **identity, "source_view": view, "table": "prices", "rows": rows,
                "first_session": first, "last_session": last,
            }
            print(f"{file.name}: {rows:,} rows", flush=True)
        for name in manifest["files"]:
            (staging / name).replace(output / name)
        index = staging / "manifest.json"
        index.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        index.replace(output / index.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    database = args.database.resolve()
    output = args.output.resolve() if args.output else database.parent / "annual"
    export_annual(database, output)


if __name__ == "__main__":
    main()
