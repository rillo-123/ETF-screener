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
    assert client.get("/api/kronos/status").json()["active"] is True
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
