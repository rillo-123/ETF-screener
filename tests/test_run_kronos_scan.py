import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/run-kronos-scan.py"


def _load():
    spec = importlib.util.spec_from_file_location("run_kronos_scan", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_publishes_dated_and_latest_csv_with_probability_filter(tmp_path, monkeypatch):
    worker = _load()
    config = json.loads(worker.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    config_path = tmp_path / "scan.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    output_root = tmp_path / "runs"
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        output = Path(command[command.index("--output") + 1])
        output.mkdir()
        (output / "observations.csv").write_text(
            "rank,ticker,profit_probability\n1,AAPL,0.7\n2,MSFT,0.4\n",
            encoding="utf-8",
        )
        (output / "summary.json").write_text('{"scored": 2}', encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(worker.subprocess, "run", fake_run)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"parquet": "fresh/prices"}})
    assert worker.main([
        "--config", str(config_path), "--output-root", str(output_root),
        "--max-stocks", "20", "--min-probability-of-profit-pct", "60",
    ]) == 0
    assert commands[0][commands[0].index("--max-stocks") + 1] == "20"
    assert commands[0][commands[0].index("--max-price") + 1] == "50"
    assert commands[0][commands[0].index("--max-20d-return-pct") + 1] == str(config["max_20d_return_pct"])
    assert commands[0][commands[0].index("--prices") + 1] == str(worker.ROOT / "fresh/prices")
    assert (output_root / "latest.csv").read_text(encoding="utf-8").count("\n") == 3
    assert "AAPL" in (output_root / "latest-qualified.csv").read_text(encoding="utf-8")
    assert "MSFT" not in (output_root / "latest-qualified.csv").read_text(encoding="utf-8")
    assert (output_root / "investing.csv").read_text(encoding="utf-8") == (
        "Symbol\nAAPL\nMSFT\n"
    )
    assert not list(output_root.glob("*/observations.csv"))
    with closing(sqlite3.connect(tmp_path / "runs.sqlite3")) as connection:
        assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_overrides_publish_named_csv_without_editing_json(tmp_path, monkeypatch):
    worker = _load()
    config = json.loads(worker.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    config_path = tmp_path / "scan.json"
    original_config = json.dumps(config)
    config_path.write_text(original_config, encoding="utf-8")
    output_root = tmp_path / "runs"
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        output = Path(command[command.index("--output") + 1])
        output.mkdir()
        (output / "observations.csv").write_text(
            "rank,ticker,raw_score\n1,AAPL,0.5\n", encoding="utf-8"
        )
        (output / "summary.json").write_text('{"scored": 1}', encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(worker.subprocess, "run", fake_run)
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"parquet": "prices"}})
    label = "profit-pct-5-days-180"
    assert worker.main([
        "--config", str(config_path), "--output-root", str(output_root),
        "--profit-pct", "5", "--days", "180", "--max-csv-tickers", "20",
        "--no-auto-calibration", "--label", label,
    ]) == 0
    command = commands[0]
    assert command[command.index("--profit-pct") + 1] == "5.0"
    assert command[command.index("--days") + 1] == "180"
    assert "--calibration-summary" not in command
    assert config_path.read_text(encoding="utf-8") == original_config
    named = output_root / f"latest-{label}.csv"
    assert named.is_file()
    assert len((output_root / f"latest-qualified-{label}.csv").read_text().splitlines()) == 1
    assert not (output_root / "latest.csv").exists()
    assert (output_root / f"investing-{label}.csv").read_text(encoding="utf-8") == (
        "Symbol\nAAPL\n"
    )
    with closing(sqlite3.connect(tmp_path / "runs.sqlite3")) as connection:
        dated = output_root / connection.execute("SELECT run_id FROM runs").fetchone()[0]
    assert worker.main([
        "--config", str(config_path), "--output-root", str(output_root),
        "--publish-run", str(dated),
    ]) == 0
    assert named.is_file()
    assert len((output_root / f"latest-qualified-{label}.csv").read_text().splitlines()) == 1
    assert not (output_root / "latest.csv").exists()


def test_follow_through_parameters_are_forwarded_to_score_command(tmp_path):
    worker = _load()
    options = json.loads((worker.ROOT / "config/kronos-follow-through.json").read_text())
    args = worker.parser_for_scan().parse_args(["--prices", str(tmp_path / "prices")])
    command = worker.scan_command(options, tmp_path / "run", args)
    for flag, value in (
        ("--recent-gain-days", "20"),
        ("--min-recent-gain-pct", "10"),
        ("--profit-pct", "5"),
        ("--days", "10"),
    ):
        assert command[command.index(flag) + 1] == value


def test_failed_scan_does_not_replace_latest(tmp_path, monkeypatch):
    worker = _load()
    output_root = tmp_path / "runs"
    output_root.mkdir()
    latest = output_root / "latest.csv"
    latest.write_text("previous", encoding="utf-8")
    monkeypatch.setattr(
        worker.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=2)
    )
    monkeypatch.setattr(worker, "get_paths", lambda: {"data": {"parquet": "fresh/prices"}})
    assert worker.main(["--output-root", str(output_root)]) == 2
    assert latest.read_text(encoding="utf-8") == "previous"


def test_publish_completed_run_without_forecasting(tmp_path, monkeypatch):
    worker = _load()
    output_root = tmp_path / "runs"
    dated = output_root / "completed"
    dated.mkdir(parents=True)
    (dated / "observations.csv").write_text(
        "rank,ticker,profit_probability\n1,AAA,0.7\n2,BBB,0.4\n", encoding="utf-8",
    )
    (dated / "summary.json").write_text('{"scored": 2}', encoding="utf-8")
    monkeypatch.setattr(worker.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("forecast ran")))
    assert worker.main([
        "--output-root", str(output_root), "--publish-run", str(dated),
    ]) == 0
    assert "AAA" in (output_root / "latest.csv").read_text(encoding="utf-8")
    assert "BBB" not in (output_root / "latest-qualified.csv").read_text(encoding="utf-8")


def test_published_csv_ranks_by_raw_score_and_stays_within_limit(tmp_path):
    worker = _load()
    output_root = tmp_path / "runs"
    dated = output_root / "completed"
    dated.mkdir(parents=True)
    rows = ["rank,ticker,raw_score,profit_probability,valuation_assessment,dslx_match,complete,hit,deadline"]
    rows.extend(f"{i},ZERO{i},0,0.7,,,False,," for i in range(1, 24))
    rows.extend(("24,POS1,0.125,0.7,Uncertain,,False,,", "25,POS2,0.25,0.4,,,False,,"))
    (dated / "observations.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (dated / "summary.json").write_text('{"scored": 25}', encoding="utf-8")

    assert worker.publish_run(dated, output_root, 50, 20, True) == 0
    published = worker.pd.read_csv(output_root / "latest.csv")
    assert len(published) == 20
    assert published.ticker.iloc[:3].tolist() == ["POS2", "POS1", "ZERO1"]
    assert published["rank"].tolist() == list(range(1, 21))
    assert worker.pd.read_csv(output_root / "investing.csv").Symbol.tolist() == (
        published.ticker.tolist()
    )
    assert "valuation_assessment" in published.columns
    assert {"dslx_match", "complete", "hit", "deadline"}.isdisjoint(published.columns)
    assert len(worker.pd.read_csv(dated / "observations.csv")) == 20
    qualified = worker.pd.read_csv(output_root / "latest-qualified.csv")
    assert "POS1" in qualified.ticker.tolist()
    assert "POS2" not in qualified.ticker.tolist()
    summary = json.loads((output_root / "latest-summary.json").read_text(encoding="utf-8"))
    assert summary["scored"] == 25
    assert summary["published"] == 20


def test_publish_retries_transient_latest_file_lock(tmp_path, monkeypatch):
    worker = _load()
    source = tmp_path / "source.csv"
    target = tmp_path / "latest.csv"
    source.write_text("new", encoding="utf-8")
    target.write_text("old", encoding="utf-8")
    replace = worker.os.replace
    calls = []
    waits = []

    def temporarily_locked(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("file is open")
        return replace(src, dst)

    monkeypatch.setattr(worker.os, "replace", temporarily_locked)
    monkeypatch.setattr(worker.time, "sleep", waits.append)
    worker.publish_csv(source, target)
    assert target.read_text(encoding="utf-8") == "new"
    assert waits == [1, 2]


def test_locked_latest_csv_keeps_dated_result_for_republish(tmp_path, monkeypatch, capsys):
    worker = _load()
    output_root = tmp_path / "runs"
    dated = output_root / "completed"
    dated.mkdir(parents=True)
    (dated / "observations.csv").write_text(
        "rank,ticker,raw_score,hit\n1,AAPL,0.5,\n", encoding="utf-8"
    )
    (dated / "summary.json").write_text('{"scored": 1}', encoding="utf-8")
    (output_root / "latest.csv").write_text("old", encoding="utf-8")

    def locked(source, target):
        if target.name == "latest.csv":
            raise PermissionError("latest.csv is open")

    monkeypatch.setattr(worker, "publish_csv", locked)
    assert worker.publish_run(dated, output_root, 50, 20, True) == 7
    assert (output_root / "latest.csv").read_text(encoding="utf-8") == "old"
    assert "hit" not in worker.pd.read_csv(dated / "observations.csv").columns
    assert "close the file" in capsys.readouterr().err


def test_migration_preview_copy_then_explicit_cleanup(tmp_path):
    worker = _load()
    root = tmp_path / "runs"
    args = ["--output-root", str(root), "--migrate-archive"]
    for ticker in ("AAA", "BBB"):
        directory = root / ticker
        directory.mkdir(parents=True)
        (directory / "summary.json").write_text('{"scored":1}')
        (directory / "observations.csv").write_text(f"ticker,signal_date\n{ticker},2026-12-18\n")
    assert worker.main(args + ["--dry-run"]) == 0
    assert not (tmp_path / "runs.sqlite3").exists()
    assert worker.main(args) == 0
    assert (root / "AAA").exists() and (root / "BBB").exists()
    assert worker.main(args + ["--remove-archived"]) == 0
    assert not list(root.iterdir())
    assert set(worker.pd.read_parquet(tmp_path / "history.parquet").ticker) == {"AAA", "BBB"}
