"""Publish the user-facing Kronos and DSLX files in one browsable directory."""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import shutil
from uuid import uuid4


DATA = Path(__file__).resolve().parents[1] / "data"
SCAN_FILES = {
    "latest.csv", "latest-qualified.csv", "latest-summary.json", "investing.csv",
}
BACKTEST_FILES = {"holdings.csv", "equity.csv", "trades.csv", "summary.json", "run.log"}
BENCHMARK_FILES = {"manifest.json", "report.json"}


def export_files(kronos: Path) -> Iterator[tuple[Path, Path]]:
    scans = kronos / "automated-runs"
    scan_exports = Path("scans/kronos")
    for filename in SCAN_FILES:
        yield scans / filename, scan_exports / "nasdaq" / filename
    for market in ("xetra", "sweden"):
        for filename in SCAN_FILES:
            path = Path(filename)
            source = scans / f"{path.stem}-{market}{path.suffix}"
            yield source, scan_exports / market / filename
    yield scans / "latest-total.csv", scan_exports / "combined/latest-total.csv"
    scan_prefixes = ("latest-", "latest-qualified-", "latest-summary-", "investing-")
    for path in scans.iterdir() if scans.is_dir() else ():
        if (path.suffix in {".csv", ".json"} and path.name not in SCAN_FILES
                and path.name != "latest-total.csv"
                and not path.stem.endswith(("-xetra", "-sweden"))
                and path.name.startswith(scan_prefixes)):
            yield path, scan_exports / "custom" / path.name

    for source_dir, label in (
        ("reinvest-backtests", "reinvest"),
        ("portfolio-backtests", "portfolio"),
    ):
        for run in (kronos / source_dir).glob("*"):
            if run.is_dir() and not run.is_symlink():
                if (run / ".exclude-exports").exists():
                    continue
                manifest = run / "manifest.json"
                external_holdings = (
                    json.loads(manifest.read_text(encoding="utf-8")).get("holdings_export")
                    if manifest.is_file() else None
                )
                for filename in BACKTEST_FILES:
                    if (filename == "holdings.csv" and external_holdings
                            and not Path(external_holdings).is_file()):
                        continue
                    yield run / filename, Path("backtests") / label / run.name / filename

    for run in kronos.glob("overnight-shadow-*"):
        if run.is_dir() and not run.is_symlink():
            for filename in BENCHMARK_FILES:
                yield run / "results" / filename, Path("benchmarks") / run.name / filename


def refresh_exports(data: Path) -> int:
    target_dir = data / "exports"
    logs = data.parent / "logs"
    refresh_files = {
        "logon-database-refresh-progress.log": "progress.log",
        "database-refresh-sessions.json": "sessions.json",
    }
    files = [
        *((logs / source, Path("refresh") / target) for source, target in refresh_files.items()),
        *export_files(data / "kronos"),
    ]
    copied = 0
    for source, relative in files:
        if source.is_symlink() or not source.is_file():
            continue
        target = target_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            before = source.stat()
            if target.is_file():
                current = target.stat()
                if (before.st_size, before.st_mtime_ns) == (current.st_size, current.st_mtime_ns):
                    continue
            shutil.copy2(source, temporary)
            after = source.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (
                    after.st_ino, after.st_size, after.st_mtime_ns):
                # The producer is still writing. Retry on the next pass.
                continue
            temporary.replace(target)
            copied += 1
        except FileNotFoundError:
            continue
        finally:
            temporary.unlink(missing_ok=True)
    return copied


if __name__ == "__main__":
    from ETF_screener.continuous_runner import (
        load_runner_config, publish_completed_prospects, publish_prospect_aggregate, retire_removed_prospects,
    )

    print(f"Refreshed {refresh_exports(DATA)} published files.")
    config = load_runner_config()
    for path in retire_removed_prospects(DATA, config):
        print(f"Archived retired DSLX exports in {path}.")
    errors = []
    for universe in config.universes:
        try:
            results = publish_completed_prospects(DATA, config, universe)
        except (OSError, RuntimeError, ValueError) as exc:
            errors.append(f"{universe}: {exc}")
            continue
        for job, result in results.items():
            if isinstance(result, int):
                print(f"Published {result} DSLX matches for {job}.")
            else:
                errors.append(f"{job}: {result}")
    for strategy in dict.fromkeys(job.file.stem for job in config.jobs):
        publish_prospect_aggregate(DATA, strategy)
    if errors:
        raise SystemExit("\n".join(errors))
