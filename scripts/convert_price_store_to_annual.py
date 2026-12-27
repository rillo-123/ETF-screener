"""Consolidate the local per-ticker source into full-schema annual Parquets."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile

import pyarrow as pa
import pyarrow.parquet as pq

from export_annual_price_parquets import FILENAME_SUFFIX, publish


ROOT = Path(__file__).resolve().parents[1]
CATALOGUES = {
    "nasdaq-stocks": ROOT / "data/exports/nasdaq-stocks-only.json",
    "nasdaq-other": ROOT / "config/nasdaq.json",
    "xetra": ROOT / "config/xetra.json",
    "sweden": ROOT / "config/sweden.json",
}


def tickers(path):
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(payload, dict) and "tickers" in payload:
        payload = payload["tickers"]
    return {symbol.upper() for symbol in payload}


def convert(source):
    inputs = sorted(source.glob(f"*{FILENAME_SUFFIX}"))
    if not inputs:
        raise ValueError(f"No per-ticker source history under {source}.")
    universes = {universe: tickers(catalogue) for universe, catalogue in CATALOGUES.items()}
    captured = datetime.now(timezone.utc).isoformat()
    partitions = defaultdict(list)
    schemas = {}
    counts = defaultdict(int)
    # The live writer replaces files atomically. Hard links retain the versions
    # read here for the duration of a conversion, including concurrent refreshes.
    with tempfile.TemporaryDirectory(prefix=".annual-source-", dir=source) as temporary:
        stage = Path(temporary)
        for file in inputs:
            ticker = file.name.removesuffix(FILENAME_SUFFIX).upper()
            universe = next((name for name, members in universes.items() if ticker in members), "other")
            frozen = stage / file.name
            frozen.hardlink_to(file)
            parquet = pq.ParquetFile(frozen)
            schemas.setdefault(tuple(parquet.schema_arrow), parquet.schema_arrow.remove_metadata())
            counts[universe] += parquet.metadata.num_rows
            partitions[universe].append(frozen)
        schema = pa.unify_schemas(list(schemas.values()), promote_options="permissive")
        if "Ticker" in schema.names:
            raise ValueError("A per-ticker source already contains a Ticker column.")
        for universe, files in sorted(partitions.items()):
            print(f"Converting {len(files):,} source tickers for {universe}.", flush=True)
            publish(files, stage, universe, {
                "source_prices": str(source), "captured_at": captured,
                "catalogue": str(CATALOGUES[universe]) if universe in CATALOGUES else None,
                "source_price_files": len(files), "source_rows": counts[universe],
            }, schema=schema)
            manifest = json.loads((stage / f"{universe}-manifest.json").read_text())
            if sum(item["rows"] for item in manifest["files"].values()) != counts[universe]:
                raise RuntimeError(f"Row totals disagree for {universe}.")

        names = []
        for universe in sorted(partitions):
            manifest_path = stage / f"{universe}-manifest.json"
            manifest = json.loads(manifest_path.read_text())
            for name in manifest["files"]:
                (stage / name).replace(source / name)
                names.append(name)
            manifest_path.replace(source / manifest_path.name)
        summary = {
            "source": str(source), "captured_at": captured, "source_price_files": len(inputs),
            "source_rows": sum(counts.values()), "source_columns": schema.names, "annual_files": sorted(names),
            "universes": {name: {"tickers": len(partitions[name]), "rows": counts[name]} for name in sorted(partitions)},
        }
        manifest = stage / "annual-source-manifest.json"
        manifest.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        manifest.replace(source / manifest.name)
    print(f"Published {len(names)} annual files under {source}, preserving {sum(counts.values()):,} rows.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "data/parquet")
    args = parser.parse_args()
    convert(args.source.resolve())


if __name__ == "__main__":
    main()
