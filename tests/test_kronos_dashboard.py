"""Dashboard controls for bounded local Kronos research jobs."""

import json

from fastapi.testclient import TestClient

from ETF_screener.dashboard.app_fast import app
from ETF_screener.dashboard import kronos_routes
from ETF_screener.dashboard.kronos_routes import KronosRequest

client = TestClient(app)


def test_kronos_legacy_form_uses_activity_and_trend_defaults():
    request = KronosRequest.model_validate(
        {
            "market": "nasdaq",
            "max_stocks": 10,
            "min_turnover": 1_000_000,
            "min_price": 5,
            "profit_pct": 25,
            "days": 30,
            "paths": 8,
        }
    )
    assert request.min_volume_ratio == 1.0
    assert request.max_drawdown_pct == 25.0
    assert request.min_20d_return_pct == 0.0
    assert request.min_range_pct == 2.0


def test_kronos_rejects_invalid_parameters():
    payload = {
        "market": "nasdaq",
        "max_stocks": 3,
        "min_turnover": 1_000_000,
        "min_price": 5,
        "min_volume_ratio": 1,
        "max_drawdown_pct": 25,
        "min_20d_return_pct": 0,
        "min_range_pct": 2,
        "profit_pct": 25,
        "days": 30,
        "paths": 16,
    }
    assert (
        client.post(
            "/api/kronos/run", json={**payload, "market": "unknown"}
        ).status_code
        == 422
    )
    assert (
        client.post("/api/kronos/run", json={**payload, "max_stocks": 501}).status_code
        == 422
    )
    assert (
        client.post("/api/kronos/run", json={**payload, "min_price": 0}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/kronos/run", json={**payload, "min_volume_ratio": -1}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/kronos/run", json={**payload, "max_drawdown_pct": 101}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/kronos/run", json={**payload, "min_20d_return_pct": -1}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/kronos/run", json={**payload, "min_range_pct": -1}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/kronos/run", json={**payload, "dslx_file": "../BAD"}
        ).status_code
        == 400
    )


def test_kronos_starts_one_bounded_job(monkeypatch, tmp_path):
    prices = tmp_path / "prices"
    prices.mkdir()
    monkeypatch.setattr(kronos_routes, "_prices_dir", lambda: prices)
    monkeypatch.setattr(kronos_routes, "RUNS", tmp_path / "runs")
    studies = tmp_path / "calibrations"
    monkeypatch.setattr(kronos_routes, "CALIBRATIONS", studies)
    monkeypatch.setattr(kronos_routes, "_active", None)
    commands = []

    class FakeProcess:
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

    process = FakeProcess()

    def fake_popen(command, **kwargs):
        commands.append((command, kwargs))
        return process

    monkeypatch.setattr(kronos_routes.subprocess, "Popen", fake_popen)
    payload = {
        "market": "nasdaq",
        "max_stocks": 3,
        "min_turnover": 1_000_000,
        "min_price": 5,
        "min_volume_ratio": 1,
        "max_drawdown_pct": 25,
        "min_20d_return_pct": 0,
        "min_range_pct": 2,
        "profit_pct": 25,
        "days": 30,
        "paths": 16,
        "dslx_file": "simple_green",
    }
    study_dir = studies / ("b" * 32)
    study_dir.mkdir(parents=True)
    params = KronosRequest.model_validate(payload).model_dump(exclude={"dslx_file"})
    params["universe"] = params.pop("market")
    params.update({"lookback": 256, "mode": "backtest"})
    (study_dir / "summary.json").write_text(
        json.dumps(
            {
                "method_version": 3,
                "parameters": params,
                "profit": {"calibration_eligible": False},
            }
        )
    )
    first = client.post("/api/kronos/run", json=payload)
    assert first.status_code == 200
    command = commands[0][0]
    assert command[2:5] == ["score", "--universe", "nasdaq"]
    assert "--max-stocks" in command and "--min-turnover" in command
    assert command[command.index("--min-volume-ratio") + 1] == "1.0"
    assert command[command.index("--max-drawdown-pct") + 1] == "25.0"
    assert command[command.index("--min-20d-return-pct") + 1] == "0.0"
    assert command[command.index("--min-range-pct") + 1] == "2.0"
    assert "--dslx" in command and "--prices" in command
    assert "--benchmark-summary" in command
    assert "--calibration-summary" not in command
    status = client.get("/api/kronos/status").json()
    assert status["active"] is True
    assert status["scan_progress"] is None
    log = tmp_path / "runs" / f"{first.json()['run_id']}.log"
    for marker, expected in [
        ("screening 25/50", {"phase": "screening", "completed": 25, "total": 50}),
        ("loading", {"phase": "loading", "completed": None, "total": None}),
        ("scoring 1/3", {"phase": "scoring", "completed": 1, "total": 3}),
        ("saving", {"phase": "saving", "completed": None, "total": None}),
    ]:
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"KRONOS_PROGRESS {marker}\n")
        assert client.get("/api/kronos/status").json()["scan_progress"] == expected
    assert client.post("/api/kronos/run", json=payload).status_code == 409
    assert client.post("/api/kronos/cancel").json()["cancelled"] is True
    assert process.terminated


def test_kronos_saved_run_is_read_and_downloaded(monkeypatch, tmp_path):
    monkeypatch.setattr(kronos_routes, "RUNS", tmp_path)
    run_id = "a" * 32
    directory = tmp_path / run_id
    directory.mkdir()
    (directory / "summary.json").write_text(
        json.dumps({"scored": 1, "parameters": {"tickers": ["AAPL"]}}),
        encoding="utf-8",
    )
    (directory / "observations.csv").write_text(
        "rank,ticker,raw_score\n1,AAPL,0.25\n", encoding="utf-8"
    )
    assert client.get("/api/kronos/runs").json()["runs"][0]["run_id"] == run_id
    result = client.get(f"/api/kronos/runs/{run_id}")
    assert result.json()["rows"][0]["raw_score"] == "0.25"
    assert client.get(f"/api/kronos/runs/{run_id}/download").status_code == 200
    assert client.get("/api/kronos/runs/not-an-id").status_code == 400


def test_kronos_archived_run_is_read_and_downloaded(monkeypatch, tmp_path):
    from ETF_screener.kronos_run_archive import archive_and_remove

    monkeypatch.setattr(kronos_routes, "RUNS", tmp_path / "dashboard-runs")
    run_id = "b" * 32
    directory = kronos_routes.RUNS / run_id
    directory.mkdir(parents=True)
    (directory / "summary.json").write_text(
        json.dumps({"scored": 1, "parameters": {"universe": "nasdaq"}}),
        encoding="utf-8",
    )
    (directory / "observations.csv").write_text(
        "rank,ticker,raw_score\n1,MSFT,0.3\n", encoding="utf-8"
    )
    archive_and_remove(directory, kronos_routes.RUNS)

    listed = client.get("/api/kronos/runs").json()["runs"]
    assert listed[0]["run_id"] == run_id
    assert listed[0]["scored"] == 1
    result = client.get(f"/api/kronos/runs/{run_id}")
    assert result.json()["rows"][0]["ticker"] == "MSFT"
    download = client.get(f"/api/kronos/runs/{run_id}/download")
    assert download.status_code == 200
    assert download.content.splitlines() == [
        b"rank,ticker,raw_score", b"1,MSFT,0.3"
    ]


def test_calibration_lookup_requires_matching_settings_and_holdout(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(kronos_routes, "CALIBRATIONS", tmp_path)
    payload = KronosRequest.model_validate(
        {
            "market": "nasdaq",
            "max_stocks": 10,
            "min_turnover": 1_000_000,
            "min_price": 5,
            "profit_pct": 15,
            "days": 30,
            "paths": 8,
        }
    )
    folder = tmp_path / ("a" * 32)
    folder.mkdir()
    params = payload.model_dump(exclude={"dslx_file"})
    params["universe"] = params.pop("market")
    params["lookback"] = 256
    params["mode"] = "backtest"
    summary = folder / "summary.json"
    summary.write_text(
        json.dumps(
            {
                "parameters": params,
                "method_version": 3,
                "calibration_eligible": True,
                "calibration": {"bucket_intervals": {"0": [0.1, 0.5]}},
            }
        )
    )
    assert kronos_routes._matching_calibration(payload) == summary
    assert (
        kronos_routes._matching_calibration(payload.model_copy(update={"days": 20}))
        is None
    )
    summary.write_text(
        json.dumps(
            {
                "parameters": params,
                "method_version": 3,
                "calibration_eligible": False,
                "calibrated_brier_test": 0.251,
                "baseline_brier_test": 0.252,
                "calibration": {"bucket_intervals": {"0": [0.1, 0.5]}},
            }
        )
    )
    assert kronos_routes._matching_calibration(payload) is None
    status = client.post("/api/kronos/validation-status", json=payload.model_dump())
    assert status.status_code == 200
    assert status.json()["eligible"] is False
    assert status.json()["calibrated_brier_test"] == 0.251
    summary.write_text(
        json.dumps(
            {
                "parameters": params,
                "method_version": 3,
                "calibration_eligible": False,
                "profit": {
                    "calibration_eligible": True,
                    "calibration": {"bucket_intervals": {"0": [0.4, 0.6]}},
                },
            }
        )
    )
    assert kronos_routes._matching_calibration(payload) == summary
    assert (
        client.post("/api/kronos/validation-status", json=payload.model_dump()).json()[
            "profit"
        ]["eligible"]
        is True
    )


def test_calibration_job_uses_historical_universe_and_target(monkeypatch, tmp_path):
    monkeypatch.setattr(kronos_routes, "CALIBRATIONS", tmp_path / "calibrations")
    monkeypatch.setattr(kronos_routes, "_prices_dir", lambda: tmp_path / "prices")
    monkeypatch.setattr(kronos_routes, "_active", None)
    commands = []

    class FakeProcess:
        def poll(self):
            return None

    def fake_popen(command, **kwargs):
        commands.append(command)
        return FakeProcess()

    monkeypatch.setattr(kronos_routes.subprocess, "Popen", fake_popen)
    payload = {
        "market": "nasdaq",
        "max_stocks": 10,
        "min_turnover": 1_000_000,
        "min_price": 5,
        "profit_pct": 15,
        "days": 30,
        "paths": 8,
    }
    response = client.post("/api/kronos/calibrate", json=payload)
    assert response.status_code == 200
    command = commands[0]
    assert command[2:5] == ["backtest", "--universe", "nasdaq"]
    assert command[command.index("--profit-pct") + 1] == "15.0"
    assert command[command.index("--days") + 1] == "30"
    log = tmp_path / "calibrations" / f"{response.json()['run_id']}.log"
    log.write_text("2024-01-01: 2 selected of 3 eligible\nAAA 2024-01-01: 0.125\n")
    status = client.get("/api/kronos/status").json()
    assert status["mode"] == "calibrate"
    assert "1/2 (50%)" in status["progress"]
