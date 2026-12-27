import importlib.util
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "publish_exports",
    Path(__file__).resolve().parents[1] / "scripts" / "publish-kronos-exports.py",
)
exports = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exports)


def test_exports_are_organized_refreshed_and_keep_internal_files_private(tmp_path):
    kronos = tmp_path / "kronos"
    files = {
        "automated-runs/latest.csv": "nasdaq",
        "automated-runs/latest-xetra.csv": "xetra",
        "automated-runs/latest-total.csv": "total",
        "automated-runs/latest-profit-pct-20.csv": "custom",
        "automated-runs/backtest-holdings-2026.csv": "legacy duplicate",
        "reinvest-backtests/monday/holdings.csv": "holdings",
        "reinvest-backtests/monday/checkpoint.json": "internal",
        "overnight-shadow-test/results/report.json": "benchmark",
    }
    for name, content in files.items():
        path = kronos / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    assert exports.refresh_exports(tmp_path) == 6
    published = tmp_path / "exports"
    assert {str(path.relative_to(published)) for path in published.rglob("*") if path.is_file()} == {
        "scans/kronos/nasdaq/latest.csv", "scans/kronos/xetra/latest.csv",
        "scans/kronos/combined/latest-total.csv", "scans/kronos/custom/latest-profit-pct-20.csv",
        "backtests/reinvest/monday/holdings.csv",
        "benchmarks/overnight-shadow-test/report.json",
    }
    assert exports.refresh_exports(tmp_path) == 0
    (kronos / "reinvest-backtests/monday/holdings.csv").write_text("new holdings", encoding="utf-8")
    assert exports.refresh_exports(tmp_path) == 1
    assert (published / "backtests/reinvest/monday/holdings.csv").read_text() == "new holdings"


def test_refresh_exports_include_only_the_public_progress_and_session_files(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "logon-database-refresh-progress.log").write_text("progress", encoding="utf-8")
    (log_dir / "database-refresh-sessions.json").write_text("{}", encoding="utf-8")
    (log_dir / "server-refresh.lock").touch()
    assert exports.refresh_exports(tmp_path / "data") == 2
    result = tmp_path / "data/exports/refresh"
    assert {path.name for path in result.iterdir()} == {"progress.log", "sessions.json"}


def test_archived_backtest_is_not_recreated_in_exports(tmp_path):
    run = tmp_path / "kronos/reinvest-backtests/archived"
    run.mkdir(parents=True)
    (run / ".exclude-exports").touch()
    (run / "equity.csv").write_text("original data", encoding="utf-8")
    assert exports.refresh_exports(tmp_path) == 0
    assert not (tmp_path / "exports/backtests/reinvest/archived").exists()
    assert (run / "equity.csv").read_text(encoding="utf-8") == "original data"
