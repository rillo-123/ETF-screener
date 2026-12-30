"""Continuous market refresh and precomputed DSLX screening."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import io
import json
import logging
import math
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import sys
import threading
from typing import Any, Callable, Iterable
import uuid

import pandas as pd

from ETF_screener.config_loader import get_paths
from ETF_screener.database import MarketDatabase
from ETF_screener.dslx import DSLXProgramInterpreter, DSLXError
from ETF_screener.kronos_candidates import _eligible_catalogue_entry
from ETF_screener.kronos_history import lock_kronos_file
from ETF_screener.latest_prospects import AGGREGATE_CSV, prospect_exports
from ETF_screener.market_catalogue import inactive_tickers, registered_tickers
from ETF_screener.market_data_service import MarketDataRefresher
from ETF_screener.market_sessions import session_on_or_before


CONFIG_SCHEMA_VERSION = "continuous_runner_v1"
CSV_SCHEMA_VERSION = "continuous_matches_v1"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "continuous_runner.json"
NASDAQ_STOCK_LIST = PROJECT_ROOT / "data" / "exports" / "nasdaq-stocks-only.json"
UNIVERSE_FILES = {
    "xetra": PROJECT_ROOT / "config" / "xetra.json",
    "nasdaq": PROJECT_ROOT / "config" / "nasdaq.json",
    "sweden": PROJECT_ROOT / "config" / "sweden.json",
    "norway": PROJECT_ROOT / "config" / "norway.json",
    "denmark": PROJECT_ROOT / "config" / "denmark.json",
}
CSV_COLUMNS = (
    "schema_version",
    "entry_date",
    "ticker",
    "name",
    "strategy",
    "job_name",
    "scan_scope",
    "entry_price",
    "signal_age",
    "scan_time",
    "required_market_date",
    "status",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "rsi",
    "candles_json",
)
PROSPECT_LIMIT = 20
PROSPECT_RANKING = "median_local_turnover_20_v1"
PROSPECT_TURNOVER = "median_turnover_20d"
LOGGER = logging.getLogger(__name__)


class ContinuousRunnerConfigError(ValueError):
    """Raised when the runner configuration is unsafe or incomplete."""


class RunnerAlreadyActiveError(RuntimeError):
    """Raised when another configured runner owns the process lock."""


@dataclass(frozen=True)
class DSLXJob:
    name: str
    file: Path
    scan_scope: str


@dataclass(frozen=True)
class JobPrices:
    market_date: str | None
    fresh: dict[str, pd.DataFrame]
    catalogue_size: int
    eligible_count: int
    loaded_count: int


@dataclass(frozen=True)
class RunnerConfig:
    path: Path
    enabled: bool
    cycle_interval_seconds: int
    retry_initial_seconds: int
    retry_max_seconds: int
    universes: tuple[str, ...]
    refresh: dict[str, Any]
    jobs: tuple[DSLXJob, ...]
    matches_csv: Path
    status_json: Path
    results_dir: Path
    history_limit: int
    lock_file: Path
    run_mode: str = "continuous"
    log_file: Path | None = None
    log_max_bytes: int = 5_000_000
    log_backup_count: int = 3
    discover_dslx: bool = False


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _resolve_project_path(raw: object, *, label: str) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise ContinuousRunnerConfigError(f"{label} must be a project-relative path")
    candidate = Path(text)
    if candidate.is_absolute():
        raise ContinuousRunnerConfigError(f"{label} must be project-relative")
    resolved = (PROJECT_ROOT / candidate).resolve()
    try:
        resolved.relative_to(PROJECT_ROOT)
    except ValueError as exc:
        raise ContinuousRunnerConfigError(
            f"{label} must remain inside the project directory"
        ) from exc
    return resolved


def _require_keys(payload: dict[str, Any], allowed: set[str], *, label: str) -> None:
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise ContinuousRunnerConfigError(f"Unknown {label} keys: {', '.join(unknown)}")


def load_runner_config(path: str | Path = DEFAULT_CONFIG_PATH) -> RunnerConfig:
    """Load and fully validate the continuous-runner JSON contract."""
    config_path = Path(path).resolve()
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ContinuousRunnerConfigError(f"Cannot read config: {config_path}") from exc
    except json.JSONDecodeError as exc:
        raise ContinuousRunnerConfigError(f"Invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ContinuousRunnerConfigError("Runner configuration must be an object")
    _require_keys(
        payload,
        {
            "schema_version",
            "enabled",
            "mode",
            "cycle_interval_seconds",
            "retry",
            "universes",
            "refresh",
            "dslx_jobs",
            "discover_dslx",
            "outputs",
        },
        label="top-level",
    )
    if payload.get("schema_version") != CONFIG_SCHEMA_VERSION:
        raise ContinuousRunnerConfigError(
            f"schema_version must be {CONFIG_SCHEMA_VERSION!r}"
        )
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise ContinuousRunnerConfigError("enabled must be true or false")
    run_mode = str(payload.get("mode", "continuous")).strip().lower()
    if run_mode not in {"once", "continuous"}:
        raise ContinuousRunnerConfigError("mode must be 'once' or 'continuous'")
    interval = payload.get("cycle_interval_seconds")
    if (
        isinstance(interval, bool)
        or not isinstance(interval, int)
        or not 60 <= interval <= 604_800
    ):
        raise ContinuousRunnerConfigError(
            "cycle_interval_seconds must be an integer between 60 and 604800"
        )

    retry = payload.get("retry")
    if not isinstance(retry, dict):
        raise ContinuousRunnerConfigError("retry must be an object")
    _require_keys(retry, {"initial_seconds", "max_seconds"}, label="retry")
    retry_initial = retry.get("initial_seconds")
    retry_max = retry.get("max_seconds")
    if (
        isinstance(retry_initial, bool)
        or not isinstance(retry_initial, int)
        or retry_initial < 5
        or isinstance(retry_max, bool)
        or not isinstance(retry_max, int)
        or retry_max < retry_initial
        or retry_max > 86_400
    ):
        raise ContinuousRunnerConfigError(
            "retry seconds must be integers with "
            "5 <= initial_seconds <= max_seconds <= 86400"
        )

    universes_raw = payload.get("universes")
    if not isinstance(universes_raw, list) or not universes_raw:
        raise ContinuousRunnerConfigError("universes must be a non-empty list")
    universes = tuple(str(value).strip().lower() for value in universes_raw)
    unknown_universes = sorted(set(universes) - set(UNIVERSE_FILES))
    if unknown_universes:
        raise ContinuousRunnerConfigError(
            f"Unknown universes: {', '.join(unknown_universes)}"
        )
    if len(set(universes)) != len(universes):
        raise ContinuousRunnerConfigError("universes must not contain duplicates")

    refresh = payload.get("refresh")
    if not isinstance(refresh, dict):
        raise ContinuousRunnerConfigError("refresh must be an object")
    _require_keys(
        refresh,
        {
            "depth",
            "stale_after_days",
            "force",
            "max_workers",
            "rebuild_shortlist",
        },
        label="refresh",
    )
    for key in ("depth", "stale_after_days", "max_workers"):
        if isinstance(refresh.get(key), bool) or not isinstance(refresh.get(key), int):
            raise ContinuousRunnerConfigError(f"refresh.{key} must be an integer")
    for key in ("force", "rebuild_shortlist"):
        if not isinstance(refresh.get(key), bool):
            raise ContinuousRunnerConfigError(f"refresh.{key} must be true or false")
    normalized_refresh = dict(refresh)
    if normalized_refresh["depth"] < 1:
        raise ContinuousRunnerConfigError("refresh.depth must be positive")
    if not 0 <= normalized_refresh["stale_after_days"] <= 30:
        raise ContinuousRunnerConfigError(
            "refresh.stale_after_days must be between 0 and 30"
        )
    if not 1 <= normalized_refresh["max_workers"] <= 16:
        raise ContinuousRunnerConfigError(
            "refresh.max_workers must be between 1 and 16"
        )

    jobs_raw = payload.get("dslx_jobs")
    if not isinstance(jobs_raw, list) or not jobs_raw:
        raise ContinuousRunnerConfigError("dslx_jobs must be a non-empty list")
    discover_dslx = payload.get("discover_dslx", False)
    if not isinstance(discover_dslx, bool):
        raise ContinuousRunnerConfigError("discover_dslx must be true or false")
    jobs: list[DSLXJob] = []
    seen_names: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    strategy_root = (PROJECT_ROOT / "strategies" / "dslx").resolve()
    for index, raw_job in enumerate(jobs_raw):
        if not isinstance(raw_job, dict):
            raise ContinuousRunnerConfigError(f"dslx_jobs[{index}] must be an object")
        _require_keys(raw_job, {"name", "file", "scan_scope"}, label="DSLX job")
        name = str(raw_job.get("name") or "").strip()
        scope = str(raw_job.get("scan_scope") or "").strip().lower()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", name):
            raise ContinuousRunnerConfigError(
                f"DSLX job name must be a safe 1-80 character identifier: {name!r}"
            )
        if scope != "all" and scope not in UNIVERSE_FILES:
            raise ContinuousRunnerConfigError(
                f"DSLX job {name!r} has unknown scan_scope {scope!r}"
            )
        raw_file = Path(str(raw_job.get("file") or "").strip())
        if raw_file.is_absolute():
            raise ContinuousRunnerConfigError(
                f"DSLX job {name!r} file must be relative"
            )
        if raw_file.parts and raw_file.parts[0].lower() == "strategies":
            strategy_path = (PROJECT_ROOT / raw_file).resolve()
        else:
            strategy_path = (strategy_root / raw_file).resolve()
        try:
            strategy_path.relative_to(strategy_root)
        except ValueError as exc:
            raise ContinuousRunnerConfigError(
                f"DSLX job {name!r} escapes strategies/dslx"
            ) from exc
        if strategy_path.suffix.lower() == ".dslx" and discover_dslx and not strategy_path.exists():
            continue
        if strategy_path.suffix.lower() != ".dslx" or not strategy_path.is_file():
            raise ContinuousRunnerConfigError(
                f"DSLX job {name!r} file does not exist: {strategy_path}"
            )
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", strategy_path.stem):
            raise ContinuousRunnerConfigError(f"Invalid DSLX file name: {strategy_path.name}")
        try:
            DSLXProgramInterpreter(strategy_path.read_text(encoding="utf-8"))
        except (OSError, DSLXError) as exc:
            raise ContinuousRunnerConfigError(
                f"Invalid DSLX job {name!r}: {exc}"
            ) from exc
        for market in universes if scope == "all" else (scope,):
            job_name = f"{market}_{name}" if scope == "all" else name
            name_key = job_name.casefold()
            pair = (strategy_path.stem, market)
            if name_key in seen_names or len(job_name) > 80:
                raise ContinuousRunnerConfigError(f"Invalid or duplicate DSLX job name: {job_name!r}")
            if pair in seen_pairs:
                raise ContinuousRunnerConfigError(
                    f"Duplicate DSLX file/scope job: {strategy_path.name} on {market}"
                )
            seen_names.add(name_key)
            seen_pairs.add(pair)
            jobs.append(DSLXJob(name=job_name, file=strategy_path, scan_scope=market))

    if discover_dslx:
        configured_stems = {job.file.stem.casefold() for job in jobs}
        for strategy_path in sorted(strategy_root.glob("*.dslx")):
            stem = strategy_path.stem
            if stem.casefold() in configured_stems or strategy_path.is_symlink() or not strategy_path.is_file():
                continue
            names = [f"{market}_{stem}" for market in universes]
            if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", stem)
                    or any(len(name) > 80 or name.casefold() in seen_names for name in names)):
                LOGGER.warning("Skipping discovered DSLX file with an invalid or conflicting name: %s", strategy_path.name)
                continue
            try:
                DSLXProgramInterpreter(strategy_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, DSLXError) as exc:
                LOGGER.warning("Skipping invalid discovered DSLX file %s: %s", strategy_path.name, exc)
                continue
            configured_stems.add(stem.casefold())
            seen_names.update(name.casefold() for name in names)
            jobs.extend(DSLXJob(name, strategy_path, market) for name, market in zip(names, universes))

    outputs = payload.get("outputs")
    if not isinstance(outputs, dict):
        raise ContinuousRunnerConfigError("outputs must be an object")
    _require_keys(
        outputs,
        {
            "matches_csv",
            "status_json",
            "results_dir",
            "history_limit",
            "lock_file",
            "log_file",
            "log_max_bytes",
            "log_backup_count",
        },
        label="outputs",
    )
    history_limit = outputs.get("history_limit", 20)
    if isinstance(history_limit, bool) or not isinstance(history_limit, int):
        raise ContinuousRunnerConfigError("outputs.history_limit must be an integer")
    if not 1 <= history_limit <= 1000:
        raise ContinuousRunnerConfigError(
            "outputs.history_limit must be between 1 and 1000"
        )
    log_max_bytes = outputs.get("log_max_bytes", 5_000_000)
    log_backup_count = outputs.get("log_backup_count", 3)
    if (
        isinstance(log_max_bytes, bool)
        or not isinstance(log_max_bytes, int)
        or not 100_000 <= log_max_bytes <= 100_000_000
    ):
        raise ContinuousRunnerConfigError(
            "outputs.log_max_bytes must be between 100000 and 100000000"
        )
    if (
        isinstance(log_backup_count, bool)
        or not isinstance(log_backup_count, int)
        or not 1 <= log_backup_count <= 20
    ):
        raise ContinuousRunnerConfigError(
            "outputs.log_backup_count must be between 1 and 20"
        )
    return RunnerConfig(
        path=config_path,
        enabled=enabled,
        cycle_interval_seconds=interval,
        retry_initial_seconds=retry_initial,
        retry_max_seconds=retry_max,
        universes=universes,
        refresh=normalized_refresh,
        jobs=tuple(jobs),
        matches_csv=_resolve_project_path(
            outputs.get("matches_csv"), label="matches_csv"
        ),
        status_json=_resolve_project_path(
            outputs.get("status_json"), label="status_json"
        ),
        results_dir=_resolve_project_path(
            outputs.get("results_dir"), label="results_dir"
        ),
        history_limit=history_limit,
        lock_file=_resolve_project_path(outputs.get("lock_file"), label="lock_file"),
        run_mode=run_mode,
        log_file=_resolve_project_path(
            outputs.get("log_file", "logs/continuous-runner.log"), label="log_file"
        ),
        log_max_bytes=log_max_bytes,
        log_backup_count=log_backup_count,
        discover_dslx=discover_dslx,
    )


class _SecretRedactionFilter(logging.Filter):
    """Redact common provider-secret forms before records reach a handler."""

    _patterns = (
        (r"(?i)(api[_-]?key|token|secret)(=|\s*:\s*)[^&\s,;]+", r"\1\2<redacted>"),
        (r"(?i)(authorization\s*:\s*bearer\s+)[^\s,;]+", r"\1<redacted>"),
    )

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for pattern, replacement in self._patterns:
            message = re.sub(pattern, replacement, message)
        record.msg = message
        record.args = ()
        return True


def configure_logging(config: RunnerConfig) -> None:
    """Attach one bounded project log handler for the runner process."""
    if config.log_file is None:
        return
    config.log_file.parent.mkdir(parents=True, exist_ok=True)
    package_logger = logging.getLogger("ETF_screener")
    resolved_log = str(config.log_file.resolve())
    for handler in package_logger.handlers:
        if (
            isinstance(handler, RotatingFileHandler)
            and str(Path(handler.baseFilename).resolve()) == resolved_log
        ):
            return
    handler = RotatingFileHandler(
        config.log_file,
        maxBytes=config.log_max_bytes,
        backupCount=config.log_backup_count,
        encoding="utf-8",
    )
    handler.addFilter(_SecretRedactionFilter())
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    package_logger.addHandler(handler)
    package_logger.setLevel(logging.INFO)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(payload, indent=2, default=str) + "\n")


def _metadata_tickers(path: Path, *, nasdaq_equities_only: bool = False) -> list[str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if nasdaq_equities_only:
        values: Iterable[object] = [
            ticker for ticker, metadata in payload.items()
            if isinstance(metadata, dict) and _eligible_catalogue_entry("nasdaq", metadata)
        ]
    elif isinstance(payload, dict) and isinstance(payload.get("tickers"), list):
        values = payload["tickers"]
    elif isinstance(payload, dict):
        values = [
            ticker
            for ticker, metadata in payload.items()
            if not isinstance(metadata, dict)
            or str(metadata.get("status", "active")).lower()
            not in {"invalid", "blacklisted", "delisted", "inactive"}
        ]
    elif isinstance(payload, list):
        values = payload
    else:
        raise ContinuousRunnerConfigError(f"Unsupported universe file: {path}")
    return list(
        dict.fromkeys(
            str(value).strip().upper() for value in values if str(value).strip()
        )
    )


def _blacklist_tickers() -> set[str]:
    path = PROJECT_ROOT / "config" / "blacklist.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    return {
        str(ticker).upper()
        for ticker, metadata in (payload.items() if isinstance(payload, dict) else [])
        if not isinstance(metadata, dict)
        or str(metadata.get("status", "invalid")).lower()
        in {"invalid", "blacklisted", "delisted", "inactive"}
    }


def _latest_frame_date(frame: pd.DataFrame) -> str | None:
    columns = {str(column).lower(): column for column in frame.columns}
    date_column = columns.get("date")
    if date_column is None or frame.empty:
        return None
    latest = pd.to_datetime(frame[date_column], errors="coerce").max()
    return None if pd.isna(latest) else str(pd.Timestamp(latest).date())


def _job_catalogue_path(job: DSLXJob, *, prospects: bool) -> Path:
    if prospects and job.scan_scope == "nasdaq" and NASDAQ_STOCK_LIST.is_file():
        return NASDAQ_STOCK_LIST
    return UNIVERSE_FILES[job.scan_scope]


def _job_catalogue_tickers(job: DSLXJob, path: Path, *, prospects: bool) -> list[str]:
    tickers = _metadata_tickers(
        path, nasdaq_equities_only=prospects and job.scan_scope == "nasdaq" and path != NASDAQ_STOCK_LIST,
    )
    if path == NASDAQ_STOCK_LIST:
        inactive = inactive_tickers(UNIVERSE_FILES["nasdaq"])
        tickers = [ticker for ticker in tickers if ticker not in inactive]
        tickers.extend(_registered_nasdaq_stocks())
    return list(dict.fromkeys(tickers))


def _registered_nasdaq_stocks() -> list[str]:
    return sorted(
        ticker for ticker, entry in registered_tickers(UNIVERSE_FILES["nasdaq"]).items()
        if _eligible_catalogue_entry("nasdaq", entry)
    )


def _catalogue_fingerprint(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes())
    if path == NASDAQ_STOCK_LIST:
        for ticker in _registered_nasdaq_stocks():
            digest.update(f"\n{ticker}".encode("utf-8"))
        for ticker in sorted(inactive_tickers(UNIVERSE_FILES["nasdaq"])):
            digest.update(f"\ninactive:{ticker}".encode("utf-8"))
    return digest.hexdigest()


def _job_rows(
    *,
    job: DSLXJob,
    matches: Iterable[Any],
    scan_time: str,
    required_market_date: str | None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for match in matches:
        item = match.as_dict()
        timestamp = pd.to_datetime(item.get("timestamp"), errors="coerce")
        if pd.isna(timestamp):
            continue
        age = int(item.get("age", 0))
        rows.append(
            {
                "schema_version": CSV_SCHEMA_VERSION,
                "entry_date": str(timestamp.date()),
                "ticker": str(item.get("ticker", "")).upper(),
                "name": str(item.get("ticker", "")).upper(),
                "strategy": str(item.get("strategy") or job.name),
                "job_name": job.name,
                "scan_scope": job.scan_scope,
                "entry_price": item.get("close"),
                "signal_age": age,
                "scan_time": scan_time,
                "required_market_date": required_market_date or "",
                "status": "Entry Signal" if age == 0 else f"Recent Entry ({age}d)",
                "open": item.get("open"),
                "high": item.get("high"),
                "low": item.get("low"),
                "close": item.get("close"),
                "volume": item.get("volume"),
                "rsi": item.get("rsi"),
                "candles_json": json.dumps(item.get("candles", []), default=str),
            }
        )
    return rows


def _evaluate_job(
    job: DSLXJob, interpreter: DSLXProgramInterpreter,
    frames: dict[str, pd.DataFrame], scan_time: str, market_date: str | None,
    *, prospects: bool, cancel_check: Callable[[], None] | None = None,
) -> list[dict[str, Any]]:
    shown = interpreter.run(
        selected=frames, universes={f"universe.{job.scan_scope}": frames},
        cancel_check=cancel_check,
    )
    rows = _job_rows(
        job=job, matches=(match for matches in shown.values() for match in matches),
        scan_time=scan_time, required_market_date=market_date,
    )
    if prospects:
        turnover = {}
        for ticker in {row["ticker"] for row in rows}:
            recent = frames[ticker].tail(20)
            value = float((recent["close"] * recent["volume"]).median())
            turnover[ticker] = value if len(recent) == 20 and math.isfinite(value) else None
        for row in rows:
            row[PROSPECT_TURNOVER] = turnover[row["ticker"]]
    return rows


def publish_match_csv(
    path: Path, rows: Iterable[dict[str, Any]], *, latest_per_ticker: bool = False,
    prospect_limit: int | None = None,
) -> list[dict[str, Any]]:
    """Atomically publish the requested snapshot of DSLX matches."""
    if latest_per_ticker:
        by_ticker = {}
        for row in sorted(rows, key=lambda match: (match["signal_age"], match["ticker"])):
            by_ticker.setdefault(row["ticker"], row)
        selected = list(by_ticker.values())
    else:
        materialized = list(rows)
        newest = max((str(row.get("entry_date", "")) for row in materialized), default="")
        selected = [row for row in materialized if str(row.get("entry_date", "")) == newest]
    columns = CSV_COLUMNS
    if prospect_limit is not None:
        selected.sort(key=lambda row: (-(row.get(PROSPECT_TURNOVER) or 0), row["ticker"]))
        selected = [{**row, "rank": rank} for rank, row in enumerate(selected[:prospect_limit], 1)]
        columns = ("rank", *CSV_COLUMNS, PROSPECT_TURNOVER)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle, fieldnames=columns, extrasaction="ignore"
            )
            writer.writeheader()
            writer.writerows(selected)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return selected


class ProcessLock:
    """Small cross-platform single-process lock backed by exclusive creation."""

    def __init__(self, path: Path):
        self.path = path
        self.acquired = False

    @staticmethod
    def _pid_is_running(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in range(2):
            try:
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    payload = json.loads(self.path.read_text(encoding="utf-8"))
                    owner_pid = int(payload.get("pid", 0))
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    owner_pid = 0
                if self._pid_is_running(owner_pid):
                    raise RunnerAlreadyActiveError(
                        f"Continuous runner already active with PID {owner_pid}"
                    )
                self.path.unlink(missing_ok=True)
                continue
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"pid": os.getpid(), "started_at": _iso_now()}, handle)
            self.acquired = True
            return
        raise RunnerAlreadyActiveError("Unable to acquire the continuous-runner lock")

    def release(self) -> None:
        if self.acquired:
            self.path.unlink(missing_ok=True)
            self.acquired = False

    def __enter__(self) -> "ProcessLock":
        self.acquire()
        return self

    def __exit__(self, _exc_type, _exc, _traceback) -> None:
        self.release()


class ContinuousRunner:
    """Coordinate complete refresh-and-screen cycles."""

    def __init__(
        self,
        config: RunnerConfig,
        *,
        stop_event: threading.Event | None = None,
        refresher_factory: Callable[..., MarketDataRefresher] = MarketDataRefresher,
    ):
        self.config = config
        self.stop_event = stop_event or threading.Event()
        self.refresher_factory = refresher_factory

    def _write_status(self, **values: Any) -> None:
        current: dict[str, Any] = {}
        if self.config.status_json.exists():
            try:
                parsed = json.loads(self.config.status_json.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    current = parsed
            except (OSError, json.JSONDecodeError):
                current = {}
        current.update(values)
        current["updated_at"] = _iso_now()
        current["schema_version"] = CONFIG_SCHEMA_VERSION
        _atomic_write_json(self.config.status_json, current)

    def _refresh_universes(self) -> tuple[dict[str, Any], list[dict[str, str]]]:
        summaries: dict[str, Any] = {}
        errors: list[dict[str, str]] = []
        for scope in self.config.universes:
            if self.stop_event.is_set():
                raise InterruptedError("Runner stop requested")
            self._write_status(phase=f"refreshing:{scope}")
            refresher = None
            try:
                refresher = self.refresher_factory(
                    db_path=get_paths()["data"]["etf_db"],
                    etfs_file=str(UNIVERSE_FILES[scope]),
                )
                result = refresher.refresh_market_data(
                    **self.config.refresh,
                    cancel_event=self.stop_event,
                )
                summaries[scope] = result
                if result.get("cancelled"):
                    raise InterruptedError("Runner stop requested")
                if int(result.get("failed", 0)):
                    errors.append(
                        {
                            "stage": f"refresh:{scope}",
                            "error": f"{result.get('failed')} symbols failed",
                        }
                    )
            except InterruptedError:
                raise
            except Exception as exc:  # keep other universes progressing
                LOGGER.exception("Universe refresh failed for %s", scope)
                summaries[scope] = {"error": str(exc)}
                errors.append({"stage": f"refresh:{scope}", "error": str(exc)})
            finally:
                database = getattr(refresher, "db", None) if refresher else None
                close = getattr(database, "close", None)
                if callable(close):
                    close()
        return summaries, errors

    def _load_job_prices(self, job: DSLXJob, market_date: str | None, *, prospects: bool) -> JobPrices:
        catalogue = _job_catalogue_path(job, prospects=prospects)
        catalogue_tickers = _job_catalogue_tickers(job, catalogue, prospects=prospects)
        blacklist = _blacklist_tickers()
        tickers = [
            ticker for ticker in catalogue_tickers if ticker not in blacklist
        ]
        with MarketDatabase(db_path=get_paths()["data"]["etf_db"]) as database:
            required_market_date = market_date
            if required_market_date is None:
                latest_by_ticker = database.get_ticker_latest_dates()
                required_market_date = max(
                    (str(latest_by_ticker[ticker]) for ticker in tickers if ticker in latest_by_ticker),
                    default=None,
                )
                loaded = database.get_ohlcv_frames(tickers)
            else:
                loaded = database.get_ohlcv_frames(tickers, end_date=required_market_date)
        fresh: dict[str, pd.DataFrame] = {}
        for ticker, frame in loaded.items():
            if not required_market_date or _latest_frame_date(frame) == required_market_date:
                fresh[ticker] = frame
        return JobPrices(required_market_date, fresh, len(catalogue_tickers), len(tickers), len(loaded))

    def _run_job(
        self, job: DSLXJob, scan_time: str, *, market_date: str | None = None,
        prospects: bool = False, prices: JobPrices | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        source = job.file.read_text(encoding="utf-8")
        if prices is None:
            prices = self._load_job_prices(job, market_date, prospects=prospects)

        def raise_if_cancelled() -> None:
            if self.stop_event.is_set():
                raise InterruptedError("Runner stop requested")

        interpreter = DSLXProgramInterpreter(source)
        rows = _evaluate_job(
            job, interpreter, prices.fresh, scan_time, prices.market_date,
            prospects=prospects, cancel_check=raise_if_cancelled,
        )
        result = {
            "job_name": job.name,
            "strategy_file": str(job.file.relative_to(PROJECT_ROOT)).replace("\\", "/"),
            "strategy_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "scan_scope": job.scan_scope,
            "scan_time": scan_time,
            "required_market_date": prices.market_date,
            "catalogue_symbols": prices.catalogue_size,
            "host_eligible_symbols": prices.eligible_count,
            "symbols_with_local_data": prices.loaded_count,
            "fresh_symbols": len(prices.fresh),
            "stale_symbols_rejected": prices.loaded_count - len(prices.fresh),
            "dslx_liquidity_rejected": int(
                interpreter.last_run_stats.get("liquidity_rejected_symbols", 0)
            ),
            "strategy_evaluated": int(
                interpreter.last_run_stats.get("evaluated_symbols", 0)
            ),
            "matches": rows,
        }
        return result, rows

    def run_cycle(self, *, skip_refresh: bool = False) -> dict[str, Any]:
        cycle_started = _iso_now()
        self._write_status(
            phase="starting",
            cycle_started_at=cycle_started,
            cycle_finished_at=None,
            next_cycle_at=None,
            last_error=None,
        )
        if skip_refresh:
            refresh_summary, errors = {"skipped": "completed by preceding refresh"}, []
        else:
            refresh_summary, errors = self._refresh_universes()
        all_rows: list[dict[str, Any]] = []
        jobs: list[dict[str, Any]] = []
        for job in self.config.jobs:
            if self.stop_event.is_set():
                raise InterruptedError("Runner stop requested")
            self._write_status(phase=f"screening:{job.name}")
            try:
                result, rows = self._run_job(job, _iso_now())
                jobs.append(result)
                all_rows.extend(rows)
            except InterruptedError:
                raise
            except Exception as exc:
                errors.append({"stage": f"dslx:{job.name}", "error": str(exc)})
                jobs.append(
                    {
                        "job_name": job.name,
                        "scan_scope": job.scan_scope,
                        "error": str(exc),
                        "matches": [],
                    }
                )

        if self.stop_event.is_set():
            raise InterruptedError("Runner stop requested")
        cycle_finished = _iso_now()
        history_payload = {
            "schema_version": CONFIG_SCHEMA_VERSION,
            "cycle_started_at": cycle_started,
            "cycle_finished_at": cycle_finished,
            "degraded": bool(errors),
            "refresh": refresh_summary,
            "jobs": jobs,
            "errors": errors,
        }
        self.config.results_dir.mkdir(parents=True, exist_ok=True)
        stamp = _utc_now().strftime("%Y%m%dT%H%M%S_%fZ")
        _atomic_write_json(
            self.config.results_dir / f"cycle_{stamp}.json", history_payload
        )
        history = sorted(self.config.results_dir.glob("cycle_*.json"), reverse=True)
        for obsolete in history[self.config.history_limit :]:
            obsolete.unlink(missing_ok=True)
        published: list[dict[str, Any]] = []
        if not errors:
            latest_dir = self.config.results_dir / "latest"
            for job_result in jobs:
                latest_payload = {
                    "schema_version": CONFIG_SCHEMA_VERSION,
                    "cycle_started_at": cycle_started,
                    "cycle_finished_at": cycle_finished,
                    "refresh": refresh_summary,
                    **job_result,
                }
                _atomic_write_json(
                    latest_dir / f"{job_result['job_name']}.json", latest_payload
                )
            published = publish_match_csv(self.config.matches_csv, all_rows)
        status_update: dict[str, Any] = {
            "phase": "degraded" if errors else "idle",
            "cycle_finished_at": cycle_finished,
            "published_matches": len(published),
            "last_error": (errors[-1]["error"] if errors else None),
        }
        if not errors:
            status_update.update(
                {
                    "last_successful_cycle": cycle_finished,
                    "latest_entry_date": (
                        published[0]["entry_date"] if published else None
                    ),
                }
            )
        self._write_status(
            **status_update,
        )
        return history_payload

    def run_continuous(self) -> int:
        failures = 0
        while not self.stop_event.is_set():
            try:
                result = self.run_cycle()
                failures = failures + 1 if result["degraded"] else 0
            except InterruptedError:
                break
            except Exception as exc:
                failures += 1
                self._write_status(phase="failed", last_error=str(exc))
            wait_seconds = (
                min(
                    self.config.retry_max_seconds,
                    self.config.retry_initial_seconds * (2 ** max(0, failures - 1)),
                )
                if failures
                else self.config.cycle_interval_seconds
            )
            next_cycle = _utc_now().timestamp() + wait_seconds
            self._write_status(
                next_cycle_at=datetime.fromtimestamp(
                    next_cycle, timezone.utc
                ).isoformat()
            )
            self.stop_event.wait(wait_seconds)
        self._write_status(phase="stopped", next_cycle_at=None)
        return 0


class ProspectExport:
    """Share the ranked prospect files and lock between live and final scans."""

    def __init__(self, data: Path, job: DSLXJob):
        self.data = data
        self.strategy = job.file.stem
        self.csv_path = prospect_exports(data, self.strategy) / job.scan_scope / "latest.csv"
        self.summary_path = self.csv_path.with_name("latest-summary.json")
        self.lock_target = data / "continuous" / f"prospect-{self.strategy}-{job.scan_scope}.json"
        self.lock_target.parent.mkdir(parents=True, exist_ok=True)

    def saved_summary(self) -> dict[str, Any]:
        if self.csv_path.is_file() and self.summary_path.is_file():
            return json.loads(self.summary_path.read_text(encoding="utf-8"))
        return {}

    def publish(
        self, result: dict[str, Any], rows: list[dict[str, Any]], *,
        catalogue_sha: str, complete: bool,
    ) -> int:
        published = publish_match_csv(
            self.csv_path, rows, latest_per_ticker=True, prospect_limit=PROSPECT_LIMIT,
        )
        _atomic_write_json(self.summary_path, {
            **result, "ranking": PROSPECT_RANKING, "prospect_limit": PROSPECT_LIMIT,
            "stock_catalogue_sha256": catalogue_sha, "refresh_complete": complete,
            "turnover_unit": "local quote currency",
            "matching_tickers": len({row["ticker"] for row in rows}),
            "published_matches": len(published),
        })
        publish_prospect_aggregate(self.data, self.strategy)
        return len(published)


def publish_prospect_aggregate(data: Path, strategy: str) -> None:
    """Combine the latest market CSVs while preserving each market's ranks."""
    root = prospect_exports(data, strategy)
    if not root.is_dir():
        return
    lock_target = data / "continuous" / f"prospect-{strategy}-aggregate.json"
    lock_target.parent.mkdir(parents=True, exist_ok=True)
    with lock_kronos_file(lock_target):
        output = io.StringIO(newline="")
        writer = csv.DictWriter(
            output, fieldnames=("rank", *CSV_COLUMNS, PROSPECT_TURNOVER), lineterminator="\n",
        )
        writer.writeheader()
        has_export = False
        for market in sorted(UNIVERSE_FILES):
            try:
                source = (root / market / "latest.csv").open(encoding="utf-8", newline="")
            except FileNotFoundError:
                continue
            with source:
                writer.writerows(csv.DictReader(source))
            has_export = True
        target = root / AGGREGATE_CSV
        if has_export:
            content = output.getvalue()
            if not target.is_file() or target.read_text(encoding="utf-8") != content:
                _atomic_write_text(target, content)


def retire_removed_prospects(data: Path, config: RunnerConfig) -> list[Path]:
    """Archive published scans for strategies removed from the active catalogue."""
    if not config.discover_dslx:
        return []
    strategy_root = PROJECT_ROOT / "strategies" / "dslx"
    active = {job.file.stem.casefold() for job in config.jobs}
    active.update(file.stem.casefold() for file in strategy_root.rglob("*.dslx"))
    retired = []
    for folder in sorted(prospect_exports(data, "").glob("*")):
        strategy = folder.name
        if (strategy.casefold() in active or folder.is_symlink()
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", strategy)
                or not any((folder / market / "latest.csv").is_file() for market in UNIVERSE_FILES)):
            continue
        lock_dir = data / "continuous"
        lock_dir.mkdir(parents=True, exist_ok=True)
        with ExitStack() as locks:
            for market in sorted(UNIVERSE_FILES):
                locks.enter_context(lock_kronos_file(lock_dir / f"prospect-{strategy}-{market}.json"))
            locks.enter_context(lock_kronos_file(lock_dir / f"prospect-{strategy}-aggregate.json"))
            if not folder.is_dir() or any(
                file.stem.casefold() == strategy.casefold() for file in strategy_root.rglob("*.dslx")
            ):
                continue
            stamp = _utc_now().strftime("%Y%m%dT%H%M%S_%fZ")
            destination = lock_dir / "retired-dslx" / stamp / strategy
            destination.parent.mkdir(parents=True)
            folder.rename(destination)
            retired.append(destination)
    return retired


class LiveStrategyScan:
    """Keep one strategy's matches and coverage during a market refresh."""

    def __init__(self, data: Path, job: DSLXJob):
        self.export = ProspectExport(data, job)
        self.job = job
        source = job.file.read_text(encoding="utf-8")
        self.strategy_sha = hashlib.sha256(source.encode("utf-8")).hexdigest()
        self.interpreter = DSLXProgramInterpreter(source)
        self.scanned: dict[str, tuple[list[dict[str, Any]], dict[str, int]]] = {}

    def update(self, frames: dict[str, pd.DataFrame], market: "LiveProspectScan") -> None:
        if not self.job.file.is_file():
            return
        scan_time = _iso_now()
        for ticker, frame in frames.items():
            rows = _evaluate_job(
                self.job, self.interpreter, {ticker: frame}, scan_time, market.market_date,
                prospects=True,
            )
            self.scanned[ticker] = (rows, self.interpreter.last_run_stats.copy())
        with lock_kronos_file(self.export.lock_target):
            if not self.job.file.is_file():
                return
            saved = self.export.saved_summary()
            saved_date = saved.get("required_market_date") or ""
            if saved_date > market.market_date or (
                saved_date == market.market_date and saved.get("refresh_complete", True)
                and saved.get("stock_catalogue_sha256") == market.catalogue_sha
                and saved.get("strategy_sha256") == self.strategy_sha
            ):
                return
            rows = [row for ticker_rows, _ in self.scanned.values() for row in ticker_rows]
            self.export.publish({
                "job_name": self.job.name,
                "strategy_file": self.job.file.relative_to(PROJECT_ROOT).as_posix(),
                "strategy_sha256": self.strategy_sha,
                "scan_scope": self.job.scan_scope,
                "scan_time": scan_time,
                "required_market_date": market.market_date,
                "catalogue_symbols": market.catalogue_size,
                "host_eligible_symbols": len(market.eligible),
                "fresh_symbols": len(self.scanned),
                "dslx_liquidity_rejected": sum(
                    stats.get("liquidity_rejected_symbols", 0) for _, stats in self.scanned.values()
                ),
                "strategy_evaluated": sum(
                    stats.get("evaluated_symbols", 0) for _, stats in self.scanned.values()
                ),
            }, rows, catalogue_sha=market.catalogue_sha, complete=False)


class LiveProspectScan:
    """Screen the configured strategies using one read of each saved price history."""

    def __init__(self, data: Path, universe: str, session: date, database: MarketDatabase):
        self.market_date = session.isoformat()
        self.database = database
        jobs = [job for job in load_runner_config().jobs if job.scan_scope == universe]
        self.scans = [LiveStrategyScan(data, job) for job in jobs]
        self.eligible: set[str] = set()
        if jobs:
            catalogue = _job_catalogue_path(jobs[0], prospects=True)
            tickers = _job_catalogue_tickers(jobs[0], catalogue, prospects=True)
            self.catalogue_sha = _catalogue_fingerprint(catalogue)
            self.catalogue_size = len(tickers)
            self.eligible = set(tickers) - _blacklist_tickers()

    def resume(self, session: date, ready_cutoff: datetime) -> None:
        if not self.eligible:
            return
        cutoff = ready_cutoff.astimezone(timezone.utc).replace(tzinfo=None)
        written = self.database.get_session_write_times(session)
        self._scan([
            ticker for ticker in self.eligible.intersection(written)
            if datetime.fromisoformat(written[ticker]) >= cutoff
        ])

    def ticker_saved(self, ticker: str) -> None:
        if ticker in self.eligible:
            self._scan([ticker])

    def _scan(self, tickers: list[str]) -> None:
        if not tickers:
            return
        loaded = self.database.get_ohlcv_frames(tickers, end_date=self.market_date)
        fresh = {ticker: frame for ticker, frame in loaded.items() if _latest_frame_date(frame) == self.market_date}
        if not fresh:
            return
        for scan in self.scans:
            try:
                scan.update(fresh, self)
            except Exception:
                LOGGER.exception("Live DSLX scan failed for %s", scan.job.name)


def publish_completed_prospects(data: Path, config: RunnerConfig, universe: str) -> dict[str, int | str]:
    """Publish any missing or changed strategy scans for the last completed session."""
    sessions_path = data.parent / "logs" / "database-refresh-sessions.json"
    jobs = [job for job in config.jobs if job.scan_scope == universe]
    if not jobs or not sessions_path.is_file():
        return {}
    sessions = json.loads(sessions_path.read_text(encoding="utf-8"))
    raw_date = sessions.get("sessions", {}).get(universe)
    db_path = Path(get_paths()["data"]["etf_db"]).resolve()
    if not raw_date or not sessions.get("database") or Path(sessions["database"]).resolve() != db_path:
        return {}
    checked_registrations = set(sessions.get("registered_tickers", sessions.get("manual_tickers", {})).get(universe, []))
    if set(registered_tickers(UNIVERSE_FILES[universe])) != checked_registrations:
        return {}
    market_date = session_on_or_before(universe, date.fromisoformat(raw_date)).isoformat()
    catalogue = _job_catalogue_path(jobs[0], prospects=True)
    catalogue_sha = _catalogue_fingerprint(catalogue)
    runner = ContinuousRunner(config)
    prices = None
    results: dict[str, int | str] = {}
    for job in jobs:
        export = ProspectExport(data, job)
        try:
            with lock_kronos_file(export.lock_target):
                saved = export.saved_summary()
                saved_date = saved.get("required_market_date") or ""
                if saved_date > market_date:
                    continue
                strategy_sha = hashlib.sha256(job.file.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
                if (saved_date == market_date
                        and saved.get("refresh_complete", True)
                        and saved.get("strategy_sha256") == strategy_sha
                        and saved.get("stock_catalogue_sha256") == catalogue_sha
                        and saved.get("ranking") == PROSPECT_RANKING
                        and saved.get("prospect_limit") == PROSPECT_LIMIT):
                    continue
                if prices is None:
                    prices = runner._load_job_prices(job, market_date, prospects=True)
                result, rows = runner._run_job(
                    job, _iso_now(), market_date=market_date, prospects=True, prices=prices,
                )
                if not job.file.is_file():
                    continue
                if _catalogue_fingerprint(catalogue) != catalogue_sha:
                    break
                if not result["fresh_symbols"]:
                    raise RuntimeError(f"No {universe} prices found for completed session {market_date}")
                del result["matches"]
                results[job.name] = export.publish(result, rows, catalogue_sha=catalogue_sha, complete=True)
        except (OSError, RuntimeError, ValueError) as exc:
            results[job.name] = str(exc)
    return results


def _install_signal_handlers(stop_event: threading.Event) -> None:
    def request_stop(_signum, _frame) -> None:
        stop_event.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        signum = getattr(signal, name, None)
        if signum is not None:
            signal.signal(signum, request_stop)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--validate-config", action="store_true")
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--continuous", action="store_true")
    parser.add_argument(
        "--skip-refresh", action="store_true",
        help="Run the configured screen on existing data after a completed refresh.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.skip_refresh and not args.once:
        parser.error("--skip-refresh requires --once")
    try:
        config = load_runner_config(args.config)
        if args.validate_config:
            print(f"Valid {CONFIG_SCHEMA_VERSION} configuration: {config.path}")
            return 0
        if not config.enabled:
            raise ContinuousRunnerConfigError("Runner is disabled in configuration")
        configure_logging(config)
        stop_event = threading.Event()
        _install_signal_handlers(stop_event)
        with ProcessLock(config.lock_file):
            runner = ContinuousRunner(config, stop_event=stop_event)
            run_once = args.once or (not args.continuous and config.run_mode == "once")
            if run_once:
                try:
                    result = (
                        runner.run_cycle(skip_refresh=True)
                        if args.skip_refresh else runner.run_cycle()
                    )
                except InterruptedError:
                    runner._write_status(
                        phase="stopped",
                        cycle_finished_at=_iso_now(),
                        next_cycle_at=None,
                        last_error="Runner stop requested",
                    )
                    raise
                return 1 if result["degraded"] else 0
            return runner.run_continuous()
    except (ContinuousRunnerConfigError, RunnerAlreadyActiveError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except InterruptedError:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
