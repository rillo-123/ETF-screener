"""Run the dashboard's Kronos score scan unattended and publish dated CSVs."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from uuid import uuid4

import pandas as pd
from ETF_screener.config_loader import get_paths
from ETF_screener.kronos_history import sync_history
from ETF_screener.kronos_run_archive import (
    archive_and_remove,
    archive_path,
    archive_run,
    preserve_published_csv,
    validate_run,
    restore_run,
)


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config/kronos-scan.json"
DEFAULT_OUTPUT = ROOT / "data/kronos/automated-runs"
SCORE_SCRIPT = ROOT / "scripts/kronos_target_research.py"
SCAN_OPTIONS = (
    "universe", "max_stocks", "min_turnover", "min_price", "max_price", "min_volume_ratio",
    "max_drawdown_pct", "min_20d_return_pct", "max_20d_return_pct",
    "min_range_pct", "profit_pct",
    "days", "paths", "lookback", "seed", "device",
)
OPTIONAL_SCAN_OPTIONS = ("recent_gain_days", "min_recent_gain_pct")


def parser_for_scan() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--publish-run", type=Path, help="Publish an already completed dated run without forecasting again")
    parser.add_argument("--migrate-archive", action="store_true", help="Copy completed run folders into SQLite")
    parser.add_argument("--dry-run", action="store_true", help="Validate migration without writing")
    parser.add_argument("--remove-archived", action="store_true", help="Remove verified folders after migration")
    parser.add_argument("--label", help="Safe suffix for the published latest files")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--prices", type=Path)
    parser.add_argument("--forecast-cache", type=Path)
    parser.add_argument("--calibration-summary", type=Path)
    parser.add_argument("--benchmark-summary", type=Path)
    parser.add_argument("--dslx-file")
    parser.add_argument("--enabled", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--rank-by-raw-score", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--auto-calibration", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--universe", choices=("nasdaq", "sweden", "xetra"))
    parser.add_argument("--device", choices=("auto", "cpu", "cuda:0"))
    for name in ("max_stocks", "max_csv_tickers", "days", "paths", "lookback", "seed"):
        parser.add_argument(f"--{name.replace('_', '-')}", type=int)
    parser.add_argument("--recent-gain-days", type=int)
    for name in (
        "min_turnover", "min_price", "max_price", "min_volume_ratio", "max_drawdown_pct",
        "min_20d_return_pct", "max_20d_return_pct", "min_range_pct", "profit_pct",
        "min_probability_of_profit_pct",
        "min_recent_gain_pct",
    ):
        parser.add_argument(f"--{name.replace('_', '-')}", type=float)
    return parser


def matching_study(options: dict) -> Path | None:
    expected = {
        key: options[key] for key in (
            "universe", "max_stocks", "min_turnover", "min_price", "max_price",
            "min_volume_ratio", "max_drawdown_pct", "min_20d_return_pct",
            "max_20d_return_pct",
            "min_range_pct", "profit_pct", "days", "paths", "lookback",
        )
    }
    expected.update({key: options[key] for key in OPTIONAL_SCAN_OPTIONS if key in options})
    studies = ROOT / "data/kronos/calibration-runs"
    for path in sorted(studies.glob("*/summary.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        parameters = summary.get("parameters", {})
        if (summary.get("method_version") == 3
                and parameters.get("mode") == "backtest"
                and all(parameters.get(key) == value for key, value in expected.items())):
            return path
    return None


def scan_command(options: dict, output: Path, args: argparse.Namespace) -> list[str]:
    command = [sys.executable, str(SCORE_SCRIPT), "score"]
    for key in SCAN_OPTIONS:
        command.extend((f"--{key.replace('_', '-')}", str(options[key])))
    for key in OPTIONAL_SCAN_OPTIONS:
        if options.get(key) is not None:
            command.extend((f"--{key.replace('_', '-')}", str(options[key])))
    command.extend(("--output", str(output)))
    configured_prices = Path(get_paths()["data"]["parquet"])
    prices = args.prices or (
        configured_prices if configured_prices.is_absolute() else ROOT / configured_prices
    )
    command.extend(("--prices", str(prices)))
    if args.forecast_cache:
        command.extend(("--forecast-cache", str(args.forecast_cache)))
    study = None
    if options.get("auto_calibration", True):
        study = matching_study(options)
    for key in ("calibration_summary", "benchmark_summary"):
        value = getattr(args, key)
        if value is None and study is not None:
            if key == "benchmark_summary":
                value = study
            else:
                summary = json.loads(study.read_text(encoding="utf-8"))
                target = summary.get("calibration", {})
                profit = summary.get("profit", {})
                if ((summary.get("calibration_eligible") and target.get("bucket_intervals"))
                        or (profit.get("calibration_eligible") and profit.get("calibration", {}).get("bucket_intervals"))):
                    value = study
        if value:
            command.extend((f"--{key.replace('_', '-')}", str(value)))
    dslx_file = options.get("dslx_file")
    if dslx_file:
        if not isinstance(dslx_file, str) or not dslx_file.replace("_", "").replace("-", "").isalnum():
            raise ValueError("dslx_file must be a DSLX strategy name")
        strategy = ROOT / "strategies/dslx" / f"{dslx_file}.dslx"
        if not strategy.is_file():
            raise ValueError(f"DSLX strategy not found: {strategy}")
        command.extend(("--dslx", str(strategy)))
    return command


def publish_csv(source: Path, target: Path) -> None:
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        shutil.copyfile(source, temporary)
        for delay in (0, 1, 2, 4, 8):
            if delay:
                time.sleep(delay)
            try:
                os.replace(temporary, target)
                break
            except PermissionError:
                if delay == 8:
                    raise
    finally:
        temporary.unlink(missing_ok=True)


def publish_run(
    output: Path, output_root: Path, threshold: float,
    max_csv_tickers: int | None = None,
    rank_by_raw_score: bool = False,
    label: str | None = None,
) -> int:
    observations = output / "observations.csv"
    summary = output / "summary.json"
    if not observations.is_file() or not summary.is_file():
        print("Kronos run has no completed result files.", file=sys.stderr)
        return 1
    frame = pd.read_csv(observations)
    summary_data = json.loads(summary.read_text(encoding="utf-8"))
    if label is None:
        label = summary_data.get("publication_label") or None
    scored_count = summary_data.get("scored", len(frame))
    if rank_by_raw_score and "raw_score" in frame.columns:
        # Stable ties preserve the model's existing order.
        frame = frame.assign(
            raw_score=pd.to_numeric(frame["raw_score"], errors="coerce")
        ).sort_values("raw_score", ascending=False, kind="stable")
    if max_csv_tickers is not None:
        frame = frame.head(max_csv_tickers).copy()
    if rank_by_raw_score and "rank" in frame.columns and "raw_score" in frame.columns:
        frame["rank"] = range(1, len(frame) + 1)
    if not frame.empty:
        frame = frame.dropna(axis=1, how="all")
        if "complete" in frame.columns and frame["complete"].eq(False).all():
            frame = frame.drop(columns="complete")
    frame.to_csv(observations, index=False)
    summary_data["scored"] = scored_count
    summary_data["published"] = len(frame)
    if label:
        summary_data["publication_label"] = label
    summary.write_text(json.dumps(summary_data, indent=2, default=str) + "\n", encoding="utf-8")
    if "profit_probability" in frame.columns:
        qualified = frame.loc[pd.to_numeric(frame.profit_probability, errors="coerce").between(threshold / 100, 1)]
    else:
        qualified = frame.iloc[:0]
    qualified_file = output / "qualified.csv"
    qualified.to_csv(qualified_file, index=False)
    investing_file = output / "investing.csv"
    frame[["ticker"]].rename(columns={"ticker": "Symbol"}).to_csv(
        investing_file, index=False
    )
    suffix = f"-{label}" if label else ""
    latest = output_root / f"latest{suffix}.csv"
    latest_summary = output_root / f"latest-summary{suffix}.json"
    try:
        with preserve_published_csv(latest, latest_summary):
            publish_csv(observations, latest)
            publish_csv(qualified_file, output_root / f"latest-qualified{suffix}.csv")
            publish_csv(investing_file, output_root / f"investing{suffix}.csv")
            publish_csv(summary, latest_summary)
    except PermissionError as exc:
        print(
            f"Could not replace the latest Kronos file because another program has it open: {exc}. "
            f"The dated results remain at {output}; close the file and rerun with --publish-run {output}.",
            file=sys.stderr,
        )
        return 7
    print(
        f"Published {len(frame)} rows to {output_root / f'latest{suffix}.csv'} "
        f"and {len(qualified)} to {output_root / f'latest-qualified{suffix}.csv'}",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = parser_for_scan()
    args = parser.parse_args(argv)
    if (args.dry_run or args.remove_archived) and not args.migrate_archive:
        parser.error("--dry-run and --remove-archived require --migrate-archive")
    if args.migrate_archive and args.publish_run:
        parser.error("Choose either migration or publication")
    if args.dry_run and args.remove_archived:
        parser.error("Cannot remove folders during a dry run")
    try:
        options = json.loads(args.config.read_text(encoding="utf-8"))
        if not isinstance(options, dict):
            raise ValueError("scan config must be an object")
        for key in SCAN_OPTIONS:
            value = getattr(args, key)
            if value is not None:
                options[key] = value
            elif key not in options:
                raise ValueError(f"missing scan setting: {key}")
        for key in OPTIONAL_SCAN_OPTIONS:
            value = getattr(args, key)
            if value is not None:
                options[key] = value
        for key in ("max_csv_tickers", "enabled", "rank_by_raw_score", "auto_calibration"):
            value = getattr(args, key)
            if value is not None:
                options[key] = value
        if (options.get("recent_gain_days") is None) != (options.get("min_recent_gain_pct") is None):
            raise ValueError("recent_gain_days and min_recent_gain_pct must be set together")
        for key in ("dslx_file", "min_probability_of_profit_pct"):
            value = getattr(args, key)
            if value is not None:
                options[key] = value
        threshold = float(options.get("min_probability_of_profit_pct", 50))
        if not 0 <= threshold <= 100:
            raise ValueError("min_probability_of_profit_pct must be 0–100")
        max_csv_tickers = options.get("max_csv_tickers")
        if max_csv_tickers is not None and (
            type(max_csv_tickers) is not int or max_csv_tickers < 1
        ):
            raise ValueError("max_csv_tickers must be a positive integer")
        rank_by_raw_score = options.get("rank_by_raw_score", False)
        if type(rank_by_raw_score) is not bool:
            raise ValueError("rank_by_raw_score must be true or false")
        if args.label and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,179}", args.label):
            raise ValueError("label must contain only lowercase letters, digits, and hyphens")
        output_root = args.output_root.resolve()
        if args.migrate_archive:
            database = archive_path(output_root)
            runs = [d for d in sorted(output_root.iterdir()) if d.is_dir()]
            for directory in runs:
                validate_run(directory, database)
                print(f"Validated {directory.name}")
            if args.dry_run or not runs:
                return 0
            for directory in runs:
                archive_run(directory, database)
            if args.remove_archived:
                sync_history(output_root.parent / "history.parquet", (output_root,))
                for directory in runs:
                    archive_and_remove(directory, output_root)
            print(f"Archived {len(runs)} completed Kronos runs to {database}")
            return 0
        output_root.mkdir(parents=True, exist_ok=True)
        if args.enabled is False:
            print("Kronos scan disabled for this run.")
            return 0
        if args.publish_run:
            output = args.publish_run.resolve()
        else:
            run_id = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
            output = output_root / run_id
            command = scan_command(options, output, args)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    if args.publish_run:
        with tempfile.TemporaryDirectory() as temporary:
            restored = Path(temporary) / output.name
            try:
                if output.is_dir():
                    for name in ("summary.json", "observations.csv"):
                        restored.mkdir(exist_ok=True)
                        shutil.copyfile(output / name, restored / name)
                else:
                    restore_run(archive_path(output_root), output.name, restored)
            except FileNotFoundError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            return publish_run(restored, output_root, threshold, max_csv_tickers, rank_by_raw_score, args.label)
    print(f"Starting Kronos scan: {run_id}", flush=True)
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode:
        print(f"Kronos scan failed with exit code {result.returncode}; no CSV published.", file=sys.stderr)
        return result.returncode
    code = publish_run(output, output_root, threshold, max_csv_tickers, rank_by_raw_score, args.label)
    if code == 0:
        archive_and_remove(output, output_root)
    return code


def run() -> int:
    if sys.platform != "win32":
        return main()
    execution_state = ctypes.windll.kernel32.SetThreadExecutionState
    execution_state.argtypes = [ctypes.c_uint32]
    execution_state.restype = ctypes.c_uint32
    continuous = 0x80000000
    system_required = 0x00000001
    previous = execution_state(continuous | system_required)
    try:
        return main()
    finally:
        if previous:
            execution_state(continuous)


if __name__ == "__main__":
    raise SystemExit(run())
