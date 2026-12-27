"""Publish a stock-history snapshot as one Parquet file per year and universe."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import time

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq


PRICE_SCHEMA = pa.schema([
    ("Date", pa.timestamp("ns")),
    ("Open", pa.float64()),
    ("High", pa.float64()),
    ("Low", pa.float64()),
    ("Close", pa.float64()),
    ("Volume", pa.float64()),
])
FILENAME_SUFFIX = "_data.parquet"


def completed_summary(snapshot):
    path = snapshot / "summary.json"
    if not path.is_file():
        return None
    summary = json.loads(path.read_text(encoding="utf-8"))
    if summary["traced_stocks"] == summary["requested_stocks"] and not summary["retryable_errors"]:
        return summary
    return None


def wait_for_snapshot(snapshot, unit):
    summary = completed_summary(snapshot)
    if summary or not unit:
        return summary
    print(f"Waiting for {snapshot / 'summary.json'}", flush=True)
    while True:
        active = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", unit], check=False,
        ).returncode == 0
        summary = completed_summary(snapshot)
        if summary:
            return summary
        if not active:
            raise RuntimeError(f"{unit} stopped before the snapshot passed its completion check.")
        time.sleep(20)


def publish(files, output, universe, manifest, first_year=None, as_of=None, schema=PRICE_SCHEMA):
    groups = {}
    for index, file in enumerate(files, 1):
        ticker = file.name.removesuffix(FILENAME_SUFFIX).upper()
        frame = pq.ParquetFile(file).read(columns=schema.names, use_threads=False).cast(schema)
        dates = frame["Date"].to_numpy()
        if np.isnat(dates).any() or (dates[1:] <= dates[:-1]).any():
            raise ValueError(f"{ticker} has missing or unordered dates.")
        if not len(dates):
            continue
        first = int(str(dates[0])[:4])
        last = int(str(dates[-1])[:4])
        if first_year is not None:
            first = max(first, first_year)
        if as_of is not None:
            last = min(last, int(str(as_of)[:4]))
        for year in range(first, last + 1):
            start = np.datetime64(f"{year}-01-01", "ns")
            end = np.datetime64(f"{year + 1}-01-01", "ns")
            if as_of is not None:
                end = min(end, as_of + np.timedelta64(1, "D"))
            first, last = dates.searchsorted([start, end])
            if last > first:
                part = frame.slice(int(first), int(last - first))
                groups.setdefault(year, []).append(part.add_column(1, "Ticker", pa.repeat(ticker, len(part))))
        if index % 800 == 0 or index == len(files):
            print(f"Read {index:,}/{len(files):,} ticker files.", flush=True)

    if not groups:
        raise ValueError("The selected universe has no bars in the export range.")
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        **manifest,
        "universe": universe,
        "sort": ["Date", "Ticker"],
        "files": {},
    }
    with TemporaryDirectory(prefix=f".{universe}-", dir=output) as temp:
        stage = Path(temp)
        for year, parts in sorted(groups.items()):
            table = pa.concat_tables(parts)
            table = table.take(pc.sort_indices(table, sort_keys=[("Date", "ascending"), ("Ticker", "ascending")]))
            file = stage / f"{year}-{universe}.parquet"
            pq.write_table(table, file, compression="zstd", use_dictionary=["Ticker"], row_group_size=65_536)
            parquet = pq.ParquetFile(file)
            if parquet.metadata.num_rows != len(table) or parquet.schema_arrow != table.schema:
                raise RuntimeError(f"Could not verify {file.name}.")
            manifest["files"][file.name] = {
                "rows": len(table), "tickers": len(parts),
                "first_session": table["Date"][0].as_py().date().isoformat(),
                "last_session": table["Date"][-1].as_py().date().isoformat(),
            }
            print(f"{file.name}: {len(table):,} rows, {len(parts):,} tickers.", flush=True)
        for name in manifest["files"]:
            (stage / name).replace(output / name)
        manifest.setdefault("as_of", max(row["last_session"] for row in manifest["files"].values()))
        index = stage / f"{universe}-manifest.json"
        index.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        index.replace(output / index.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path)
    source.add_argument("--prices", type=Path)
    parser.add_argument("--catalogue", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--universe", default="nasdaq-stocks")
    parser.add_argument("--wait-for", metavar="SYSTEMD_UNIT")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.universe):
        parser.error("Use a lowercase, hyphen-separated universe name.")
    if args.snapshot:
        if args.catalogue:
            parser.error("A snapshot already specifies its ticker universe.")
        snapshot = args.snapshot.resolve()
        summary = wait_for_snapshot(snapshot, args.wait_for)
        if summary is None:
            parser.error("The source snapshot has no complete coverage summary.")
        files = sorted((snapshot / "prices").glob(f"*{FILENAME_SUFFIX}"))
        expected = summary["requested_stocks"] - summary["stocks_without_any_bars"]
        if len(files) != expected:
            parser.error(f"Expected {expected} ticker files, found {len(files)}.")
        publish(files, args.output.resolve(), args.universe,
                {"source_snapshot": str(snapshot), "as_of": summary["as_of"]},
                first_year=summary["target_first_year"], as_of=np.datetime64(summary["as_of"], "ns"))
    else:
        if not args.catalogue or args.wait_for:
            parser.error("Local price stores require a ticker catalogue.")
        catalogue = args.catalogue.resolve()
        tickers = json.loads(catalogue.read_text(encoding="utf-8-sig"))
        if isinstance(tickers, dict) and "tickers" in tickers:
            tickers = tickers["tickers"]
        tickers = sorted({ticker.upper() for ticker in tickers})
        if any(not re.fullmatch(r"[A-Z0-9.^=* -]+", ticker) for ticker in tickers):
            parser.error("The catalogue contains unsupported ticker names.")
        prices = args.prices.resolve()
        selected = {ticker: prices / f"{ticker.lower()}{FILENAME_SUFFIX}" for ticker in tickers}
        files = [file for file in selected.values() if file.is_file()]
        publish(files, args.output.resolve(), args.universe, {
            "source_prices": str(prices), "source_catalogue": str(catalogue),
            "catalogue_tickers": len(tickers), "price_files": len(files),
            "tickers_without_price_files": [ticker for ticker, file in selected.items() if not file.is_file()],
        })


if __name__ == "__main__":
    main()
