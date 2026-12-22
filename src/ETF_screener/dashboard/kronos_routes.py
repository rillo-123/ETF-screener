"""Local, bounded Kronos research jobs for the dashboard."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ETF_screener.config_loader import get_paths
from ETF_screener.kronos_run_archive import (
    archive_path,
    archived_runs,
    run_artifacts,
)

ROOT = Path(__file__).resolve().parents[3]
RUNNER = ROOT / "scripts" / "kronos_target_research.py"
RUNS = ROOT / "data" / "kronos" / "dashboard-runs"
CALIBRATIONS = ROOT / "data" / "kronos" / "calibration-runs"
DSLX = ROOT / "strategies" / "dslx"
RUN_RE = re.compile(r"^[a-f0-9]{32}$")
SCAN_PROGRESS_RE = re.compile(
    r"KRONOS_PROGRESS (?:(screening|scoring) (\d+)/(\d+)|(loading|saving))"
)

router = APIRouter(prefix="/api/kronos", tags=["kronos"])
_lock = Lock()
_active: dict | None = None


class KronosRequest(BaseModel):
    market: Literal["nasdaq", "sweden", "xetra"] = "nasdaq"
    max_stocks: int = Field(ge=1, le=500)
    min_turnover: float = Field(ge=0, le=10_000_000_000)
    min_price: float = Field(gt=0, le=1_000_000)
    min_volume_ratio: float = Field(default=1.0, ge=0, le=10)
    max_drawdown_pct: float = Field(default=25.0, ge=0, le=100)
    min_20d_return_pct: float = Field(default=0.0, ge=0, le=100)
    min_range_pct: float = Field(default=2.0, ge=0, le=100)
    profit_pct: float = Field(gt=0, le=100)
    days: int = Field(ge=1, le=60)
    paths: int = Field(ge=1, le=32)
    dslx_file: str | None = None


def _run_dir(run_id: str) -> Path:
    if not RUN_RE.fullmatch(run_id):
        raise HTTPException(status_code=400, detail="Invalid run ID")
    return RUNS / run_id


def _prices_dir() -> Path:
    configured = Path(get_paths()["data"]["parquet"])
    return configured if configured.is_absolute() else ROOT / configured


def _status_locked() -> dict:
    if _active is None:
        return {"active": False, "run_id": None}
    process = _active["process"]
    code = process.poll()
    log_path = _active["log_path"]
    lines = (
        log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if log_path.exists()
        else []
    )
    scan_progress = None
    if _active.get("mode") == "score":
        for line in reversed(lines):
            match = SCAN_PROGRESS_RE.fullmatch(line)
            if match:
                phase, completed, total, unmeasured_phase = match.groups()
                scan_progress = {
                    "phase": phase or unmeasured_phase,
                    "completed": int(completed) if completed is not None else None,
                    "total": int(total) if total is not None else None,
                }
                break
    progress = next(
        (
            line
            for line in reversed(lines)
            if re.match(r"^[A-Z0-9.\-]+ \d{4}-\d{2}-\d{2}:", line)
        ),
        next(
            (line for line in reversed(lines) if not line.startswith("KRONOS_PROGRESS ")),
            "",
        ),
    )
    if _active.get("mode") == "calibrate":
        selected = sum(
            int(match.group(1))
            for line in lines
            if (match := re.match(r"^\d{4}-\d{2}-\d{2}: (\d+) selected", line))
        )
        scored = sum(
            bool(re.match(r"^[A-Z0-9.\-]+ \d{4}-\d{2}-\d{2}:", line)) for line in lines
        )
        if selected:
            progress = (
                f"{progress} · {scored}/{selected} ({100 * scored / selected:.0f}%)"
            )
    return {
        "active": code is None,
        "run_id": _active["run_id"],
        "mode": _active.get("mode", "score"),
        "exit_code": code,
        "progress": progress,
        "scan_progress": scan_progress,
        "error": "\n".join(lines[-6:]) if code not in (None, 0) else None,
        "cancelled": bool(_active.get("cancelled")),
    }


def _matching_study(payload: KronosRequest) -> tuple[Path, dict] | None:
    expected = payload.model_dump(exclude={"dslx_file"})
    expected["universe"] = expected.pop("market")
    expected["lookback"] = 256
    for path in sorted(
        CALIBRATIONS.glob("*/summary.json"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    ):
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        params = summary.get("parameters", {})
        if (
            summary.get("method_version") == 3
            and params.get("mode") == "backtest"
            and all(params.get(key) == value for key, value in expected.items())
        ):
            return path, summary
    return None


def _matching_calibration(payload: KronosRequest) -> Path | None:
    study = _matching_study(payload)
    if study and (
        study[1].get("calibration_eligible")
        and study[1].get("calibration", {}).get("bucket_intervals")
        or study[1].get("profit", {}).get("calibration_eligible")
        and study[1].get("profit", {}).get("calibration", {}).get("bucket_intervals")
    ):
        return study[0]
    return None


@router.post("/validation-status")
def kronos_validation_status(payload: KronosRequest) -> dict:
    study = _matching_study(payload)
    if study is None:
        return {"available": False}
    path, summary = study
    return {
        "available": True,
        "run_id": path.parent.name,
        "eligible": bool(summary.get("calibration_eligible")),
        "train": summary.get("train"),
        "test": summary.get("test"),
        "holdout_dates": summary.get("holdout_dates"),
        "calibrated_brier_test": summary.get("calibrated_brier_test"),
        "baseline_brier_test": summary.get("baseline_brier_test"),
        "holdout_hit_rate": summary.get("holdout_hit_rate"),
        "holdout_rate_interval": summary.get("holdout_rate_interval"),
        "profit": {
            "eligible": bool(summary.get("profit", {}).get("calibration_eligible")),
            "train": summary.get("profit", {}).get("train"),
            "test": summary.get("profit", {}).get("test"),
            "holdout_dates": summary.get("profit", {}).get("holdout_dates"),
            "calibrated_brier_test": summary.get("profit", {}).get(
                "calibrated_brier_test"
            ),
            "baseline_brier_test": summary.get("profit", {}).get("baseline_brier_test"),
            "holdout_hit_rate": summary.get("profit", {}).get("holdout_hit_rate"),
            "holdout_rate_interval": summary.get("profit", {}).get(
                "holdout_rate_interval"
            ),
        },
    }


@router.get("/options")
def kronos_options() -> dict:
    files = sorted(path.stem for path in DSLX.glob("*.dslx") if path.is_file())
    return {
        "available": RUNNER.is_file()
        and (ROOT / "data/kronos/source/model").is_dir()
        and (ROOT / "data/kronos/models/Kronos-small").is_dir()
        and (ROOT / "data/kronos/models/Kronos-Tokenizer-base").is_dir(),
        "dslx_files": files,
        "markets": ["nasdaq", "sweden", "xetra"],
        "max_stocks": 500,
        "max_days": 60,
        "max_paths": 32,
    }


@router.get("/status")
def kronos_status() -> dict:
    with _lock:
        return _status_locked()


@router.post("/run")
def start_kronos_run(payload: KronosRequest) -> dict:
    if not RUNNER.is_file():
        raise HTTPException(
            status_code=503, detail="Kronos research runner is unavailable"
        )
    prices = _prices_dir()
    strategy = None
    if payload.dslx_file:
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", payload.dslx_file):
            raise HTTPException(status_code=400, detail="Invalid DSLX file")
        strategy = DSLX / f"{payload.dslx_file}.dslx"
        if not strategy.is_file():
            raise HTTPException(status_code=400, detail="DSLX file not found")
    with _lock:
        if _status_locked()["active"]:
            raise HTTPException(
                status_code=409, detail="A Kronos job is already running"
            )
        run_id = uuid4().hex
        directory = _run_dir(run_id)
        directory.parent.mkdir(parents=True, exist_ok=True)
        command = [
            sys.executable,
            str(RUNNER),
            "score",
            "--universe",
            payload.market,
            "--max-stocks",
            str(payload.max_stocks),
            "--min-turnover",
            str(payload.min_turnover),
            "--min-price",
            str(payload.min_price),
            "--min-volume-ratio",
            str(payload.min_volume_ratio),
            "--max-drawdown-pct",
            str(payload.max_drawdown_pct),
            "--min-20d-return-pct",
            str(payload.min_20d_return_pct),
            "--min-range-pct",
            str(payload.min_range_pct),
            "--profit-pct",
            str(payload.profit_pct),
            "--days",
            str(payload.days),
            "--paths",
            str(payload.paths),
            "--prices",
            str(prices),
            "--output",
            str(directory),
        ]
        calibration = _matching_calibration(payload)
        if calibration:
            command.extend(["--calibration-summary", str(calibration)])
        study = _matching_study(payload)
        if study:
            command.extend(["--benchmark-summary", str(study[0])])
        if strategy:
            command.extend(["--dslx", str(strategy)])
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        log_path = directory.parent / f"{run_id}.log"
        with log_path.open("w", encoding="utf-8") as log:
            try:
                process = subprocess.Popen(
                    command,
                    cwd=ROOT,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                )
            except OSError as exc:
                raise HTTPException(
                    status_code=503, detail=f"Could not start Kronos: {exc}"
                ) from exc
        global _active
        _active = {
            "run_id": run_id,
            "process": process,
            "directory": directory,
            "log_path": log_path,
            "cancelled": False,
            "mode": "score",
        }
        return {"run_id": run_id, "active": True}


@router.post("/calibrate")
def start_kronos_calibration(payload: KronosRequest) -> dict:
    if not RUNNER.is_file():
        raise HTTPException(
            status_code=503, detail="Kronos research runner is unavailable"
        )
    with _lock:
        if _status_locked()["active"]:
            raise HTTPException(
                status_code=409, detail="A Kronos job is already running"
            )
        run_id = uuid4().hex
        CALIBRATIONS.mkdir(parents=True, exist_ok=True)
        directory = CALIBRATIONS / run_id
        command = [
            sys.executable,
            str(RUNNER),
            "backtest",
            "--universe",
            payload.market,
            "--max-stocks",
            str(payload.max_stocks),
            "--min-turnover",
            str(payload.min_turnover),
            "--min-price",
            str(payload.min_price),
            "--min-volume-ratio",
            str(payload.min_volume_ratio),
            "--max-drawdown-pct",
            str(payload.max_drawdown_pct),
            "--min-20d-return-pct",
            str(payload.min_20d_return_pct),
            "--min-range-pct",
            str(payload.min_range_pct),
            "--profit-pct",
            str(payload.profit_pct),
            "--days",
            str(payload.days),
            "--paths",
            str(payload.paths),
            "--lookback",
            "256",
            "--step",
            "20",
            "--start",
            "2024-01-01",
            "--end",
            datetime.now(timezone.utc).date().isoformat(),
            "--prices",
            str(_prices_dir()),
            "--output",
            str(directory),
        ]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        log_path = CALIBRATIONS / f"{run_id}.log"
        with log_path.open("w", encoding="utf-8") as log:
            try:
                process = subprocess.Popen(
                    command,
                    cwd=ROOT,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                )
            except OSError as exc:
                raise HTTPException(
                    status_code=503, detail=f"Could not start calibration: {exc}"
                ) from exc
        global _active
        _active = {
            "run_id": run_id,
            "process": process,
            "directory": directory,
            "log_path": log_path,
            "cancelled": False,
            "mode": "calibrate",
        }
        return {"run_id": run_id, "active": True}


@router.get("/calibrations/{run_id}")
def get_kronos_calibration(run_id: str) -> dict:
    if not RUN_RE.fullmatch(run_id):
        raise HTTPException(status_code=400, detail="Invalid run ID")
    summary_path = CALIBRATIONS / run_id / "summary.json"
    if not summary_path.is_file():
        raise HTTPException(status_code=404, detail="Calibration is not finished")
    return json.loads(summary_path.read_text(encoding="utf-8"))


@router.post("/cancel")
def cancel_kronos_run() -> dict:
    with _lock:
        if _active is None or _active["process"].poll() is not None:
            raise HTTPException(status_code=409, detail="No Kronos job is running")
        _active["process"].terminate()
        _active["cancelled"] = True
        return {"run_id": _active["run_id"], "cancelled": True}


@router.get("/runs")
def list_kronos_runs() -> dict:
    runs_by_id = {}
    for summary_path in RUNS.glob("*/summary.json"):
        if RUN_RE.fullmatch(summary_path.parent.name):
            try:
                modified = summary_path.stat().st_mtime
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                continue
            runs_by_id[summary_path.parent.name] = {
                "run_id": summary_path.parent.name,
                "scored": summary.get("scored", 0),
                "created_at": datetime.fromtimestamp(
                    modified, timezone.utc
                ).isoformat(),
                "parameters": summary.get("parameters", {}),
            }
    runs_by_id.update({
        row["run_id"]: {
            "run_id": row["run_id"],
            "scored": row["summary"].get("scored", 0),
            "created_at": row["created_at"],
            "parameters": row["summary"].get("parameters", {}),
        }
        for row in archived_runs(archive_path(RUNS), limit=20)
        if RUN_RE.fullmatch(row["run_id"])
    })
    return {"runs": sorted(
        runs_by_id.values(), key=lambda row: row["created_at"], reverse=True
    )[:20]}


@router.get("/runs/{run_id}")
def get_kronos_run(run_id: str) -> dict:
    directory = _run_dir(run_id)
    summary_path = directory / "summary.json"
    csv_path = directory / "observations.csv"
    try:
        summary_bytes = summary_path.read_bytes()
        csv_bytes = csv_path.read_bytes()
    except FileNotFoundError:
        files = run_artifacts(archive_path(RUNS), run_id)
        summary_bytes = files.get("summary.json")
        csv_bytes = files.get("observations.csv")
    if summary_bytes is None or csv_bytes is None:
        raise HTTPException(
            status_code=404, detail="Run is not finished or does not exist"
        )
    rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
    return {
        "run_id": run_id,
        "summary": json.loads(summary_bytes.decode("utf-8")),
        "rows": rows,
        "download_url": f"/api/kronos/runs/{run_id}/download",
    }


@router.get("/runs/{run_id}/download")
def download_kronos_run(run_id: str) -> Response:
    csv_path = _run_dir(run_id) / "observations.csv"
    try:
        content = csv_path.read_bytes()
    except FileNotFoundError:
        content = run_artifacts(archive_path(RUNS), run_id).get("observations.csv")
    if content is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return Response(
        content=content, media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="kronos-{run_id}.csv"'},
    )
