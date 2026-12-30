"""FastAPI dashboard application."""

# mypy: ignore-errors

import inspect
import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import os
import re
import json
import logging as _logging_mod
import math
import uuid
from collections import OrderedDict, deque
from functools import lru_cache
from datetime import date, datetime, timezone
from io import StringIO
import numpy as np
import pandas as pd
import yfinance as yf
from typing import Any, Optional
from pathlib import Path
from threading import Event, Lock

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ETF_screener.cache_policy import cache_is_fresh, trim_cache
from ETF_screener.dashboard.assets import dashboard_script_urls
from ETF_screener.dashboard.kronos_routes import router as kronos_router
from ETF_screener.dashboard.prospects_routes import router as prospects_router
from ETF_screener.dashboard.swarm_routes import router as swarm_router
from ETF_screener.database import MarketDatabase
from ETF_screener.dslx import (
    DSLXError,
    DSLXInterpreter,
    DSLXProgramInterpreter,
    backtest_signals as dslx_backtest_signals,
    parse_program,
)
from ETF_screener.backtester import Backtester
from ETF_screener.config_loader import get_paths
from ETF_screener.continuous_runner import (
    CSV_COLUMNS as CONTINUOUS_MATCH_COLUMNS,
    CSV_SCHEMA_VERSION as CONTINUOUS_MATCH_SCHEMA_VERSION,
    DEFAULT_CONFIG_PATH as CONTINUOUS_RUNNER_DEFAULT_CONFIG,
    ContinuousRunnerConfigError,
    load_runner_config,
)
from ETF_screener.dsl_parser import (
    STRATEGY_STRUCTURE_AXIS_CATALOG,
    parse_strategy_scripts,
    parse_strategy_structure_profile,
)
from ETF_screener.google_drive_exports import (
    GoogleDriveExportError,
    GoogleSheetsDriveExporter,
    build_screen_google_sheet_title,
)
from ETF_screener.logging_setup import setup_logging, get_log_file
from ETF_screener.market_data_service import (
    MarketDataRefresher,
    filter_low_vitality_nasdaq_tickers,
    load_nasdaq_focus,
)
from ETF_screener.query_service import MarketQueryService
from ETF_screener.shortlist_engine import ShortlistEngine
from ETF_screener.ucits_catalogue import (
    CatalogueError,
    compare_catalogue,
    filter_catalogue,
    load_catalogue,
)
from ETF_screener.screener_controls import (
    DEFAULT_MACD_CROSS_MODE,
    DEFAULT_PRICE_EMA_CROSS_MODE,
    DEFAULT_PRICE_EMA_EVENT_AGE,
    DEFAULT_PRICE_EMA_PERIOD,
    DEFAULT_PRICE_EMA_SOURCE,
    DEFAULT_RSI_CROSS_MODE,
    DEFAULT_SCREEN_FILTERS,
    DEFAULT_RSI_CROSS_VALUE,
    DEFAULT_STOCH_CROSS_MODE,
    DEFAULT_STOCH_CROSS_VALUE,
    DEFAULT_STOCH_CROSS_REGION,
    DEFAULT_SUPERTREND_EVENT_ENABLED,
    DEFAULT_SUPERTREND_CROSS_MODE,
    DEFAULT_VOLUME_MAX,
    normalize_screen_filters,
    screen_with_controls,
)
from ETF_screener.sliding_window_research import (
    PREPARED_FRAME_CACHE,
    RESEARCH_COLUMNS,
    analyze_ticker_windows,
    build_research_pattern_analysis,
    calculate_research_rates,
    prepare_research_frame,
)
from ETF_screener.scripts.churn_strategies import (
    evaluate_strategies,
    find_recent_entry_days,
    filter_tickers_by_exchange_and_list,
    parse_dsl_content,
)

try:
    from ETF_screener.plotter_plotly import InteractivePlotter as _InteractivePlotter
except ModuleNotFoundError as exc:
    # Keep the dashboard API importable when Plotly is not installed. Chart
    # endpoints will surface a clearer error if they are invoked.
    if exc.name != "plotly" and not str(exc.name).startswith("plotly"):
        raise
    _InteractivePlotter = None

InteractivePlotter: Any | None = _InteractivePlotter

app = FastAPI(title="Stock Screener API")
app.include_router(kronos_router)
app.include_router(prospects_router)
app.include_router(swarm_router)

# Initialise logging as early as possible so that all subsequent imports and
# uvicorn log records are captured in the timestamped debug file.
logger = setup_logging()

CUSTOM_TICKER_LIST_SCHEMA_VERSION = "custom_ticker_lists_v3"
CUSTOM_TICKER_LIST_CONFIG_PATH = Path("config") / "custom_ticker_list.json"
CUSTOM_TICKER_LIST_DEFAULT_NAME = "My List"
SCREEN_PRESET_SCHEMA_VERSION = "screen_presets_v1"
CONTINUOUS_RUNNER_CONFIG_PATH = CONTINUOUS_RUNNER_DEFAULT_CONFIG
SCREEN_PRESET_CONFIG_PATH = Path("config") / "screener_presets.json"
SCREEN_PRESET_DEFAULT_NAME = "Sequence Default"
XETRA_METADATA_PATH = Path("config") / "xetra.json"
SWEDEN_METADATA_PATH = Path("config") / "sweden.json"
NORWAY_METADATA_PATH = Path("config") / "norway.json"
DENMARK_METADATA_PATH = Path("config") / "denmark.json"
NASDAQ_METADATA_PATH = Path("config") / "nasdaq.json"
LEGACY_ETFS_METADATA_PATH = Path("config") / "etfs.json"
BLACKLIST_PATH = Path("config") / "blacklist.json"
SCREEN_EXPORTS_DIR = Path("data") / "exports"
BACKTEST_EXPORTS_DIR = Path("data") / "backtests"
RESEARCH_EXPORTS_DIR = Path("data") / "research"
BACKTEST_METRICS = [
    {
        "key": "target_hit_rate_pct",
        "label": "Target Probability (%)",
        "kind": "percent",
    },
    {"key": "target_speed_score_pct", "label": "Target Speed Score", "kind": "score"},
    {"key": "target_days_to_hit", "label": "Days to Target", "kind": "days"},
    {"key": "quality_score", "label": "Quality Score", "kind": "score"},
    {"key": "return_pct", "label": "Return (%)", "kind": "percent"},
    {"key": "win_rate_pct", "label": "Win Rate (%)", "kind": "percent"},
    {"key": "sharpe", "label": "Sharpe", "kind": "ratio"},
    {"key": "profit_factor", "label": "Profit Factor", "kind": "ratio"},
    {"key": "max_dd_pct", "label": "Max Drawdown (%)", "kind": "percent"},
    {"key": "trades", "label": "Trades", "kind": "count"},
    {"key": "days_since_entry", "label": "Days Since Entry", "kind": "days"},
]
BACKTEST_STRATEGY_AXIS_CATALOG = [
    dict(item) for item in STRATEGY_STRUCTURE_AXIS_CATALOG
]
_JOB_PROGRESS_LOCK = Lock()
_JOB_PROGRESS_STATE: dict[str, object] = {
    "job": None,
    "phase": "idle",
    "label": "Idle",
    "detail": "",
    "pct": 0.0,
    "active": False,
    "updated_at": None,
    "error": None,
    "payload": None,
}
_JOB_CANCELLATION_LOCK = Lock()
_JOB_CANCELLATION_EVENTS: dict[str, tuple[str, Event]] = {}
_SCREEN_EVENT_LOCK = Lock()
_SCREEN_EVENT_RUNS: dict[str, dict[str, object]] = {}
_SCREEN_EVENT_MAX_RUNS = 8
_SCREEN_EVENT_MAX_EVENTS = 2500
_BACKTEST_EVENT_LOCK = Lock()
_BACKTEST_EVENT_RUNS: dict[str, dict[str, object]] = {}
_BACKTEST_EVENT_MAX_RUNS = 8
_BACKTEST_EVENT_MAX_EVENTS = 2000
_SCOPED_SHORTLIST_CACHE_LOCK = Lock()
_SCOPED_SHORTLIST_CACHE: "OrderedDict[str, pd.DataFrame]" = OrderedDict()
_SCOPED_SHORTLIST_CACHE_MAX_ENTRIES = 16
SCREEN_OVERBOUGHT_RSI_THRESHOLD = 70.0
SCREEN_MIN_RECENT_AVG_VOLUME = 50_000.0
SCREEN_MIN_RECENT_AVG_DOLLAR_VOLUME = 500_000.0
SCREEN_MAX_RECENT_ZERO_VOLUME_ROWS = 1
# A chart should not block on Yahoo for a normal one-to-three-day exchange
# reporting gap. The explicit market-data refresh remains responsible for
# deliberately topping up stale data.
CHART_CACHE_STALE_AFTER_DAYS = 3
PLAYBOOK_DEFAULT_RISK_PCT = 5.0
PLAYBOOK_MIN_AVG_VOLUME_20 = 250_000.0
PLAYBOOK_MIN_RSI = 45.0
PLAYBOOK_MAX_RSI = 65.0
PLAYBOOK_MAX_SIGNAL_AGE_DAYS = 5
PLAYBOOK_MIN_PULLBACK_PCT = 2.0
PLAYBOOK_MAX_PULLBACK_PCT = 8.0
PLAYBOOK_MIN_WATCH_RULES = 4


def _safe_float(val, default=None):
    """Return val as float, or default if it is NaN/inf/None."""
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


class DashboardJobCancelled(Exception):
    """Raised when a dashboard job observes a cooperative stop request."""


def _begin_cancellable_job(
    job: str, request_id: str | None = None
) -> tuple[str, Event]:
    """Register one active cancellable job and reject overlapping work."""
    safe_request_id = str(request_id or uuid.uuid4().hex).strip() or uuid.uuid4().hex
    cancel_event = Event()
    with _JOB_CANCELLATION_LOCK:
        existing = _JOB_CANCELLATION_EVENTS.get(job)
        if existing is not None and not existing[1].is_set():
            raise HTTPException(
                status_code=409, detail=f"A {job} job is already running"
            )
        _JOB_CANCELLATION_EVENTS[job] = (safe_request_id, cancel_event)
    return safe_request_id, cancel_event


def _finish_cancellable_job(job: str, request_id: str) -> None:
    """Remove a cancellation token without disturbing a newer job."""
    with _JOB_CANCELLATION_LOCK:
        existing = _JOB_CANCELLATION_EVENTS.get(job)
        if existing is not None and existing[0] == request_id:
            _JOB_CANCELLATION_EVENTS.pop(job, None)


def _request_job_cancellation(job: str, request_id: str | None = None) -> bool:
    """Signal the current job, optionally requiring its request identifier."""
    with _JOB_CANCELLATION_LOCK:
        existing = _JOB_CANCELLATION_EVENTS.get(job)
        if existing is None:
            return False
        active_request_id, cancel_event = existing
        if request_id and active_request_id != request_id:
            return False
        cancel_event.set()
        return True


def _raise_if_cancelled(cancel_event: Event) -> None:
    if cancel_event.is_set():
        raise DashboardJobCancelled("Job cancelled by user")


def _new_screen_event_run(run_id: str) -> None:
    """Create a bounded event stream for one screen request."""
    with _SCREEN_EVENT_LOCK:
        _SCREEN_EVENT_RUNS[run_id] = {
            "run_id": run_id,
            "events": deque(maxlen=_SCREEN_EVENT_MAX_EVENTS),
            "next_seq": 1,
            "active": True,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        while len(_SCREEN_EVENT_RUNS) > _SCREEN_EVENT_MAX_RUNS:
            oldest_run_id = next(iter(_SCREEN_EVENT_RUNS))
            if oldest_run_id == run_id and len(_SCREEN_EVENT_RUNS) == 1:
                break
            _SCREEN_EVENT_RUNS.pop(oldest_run_id, None)


def _append_screen_event(
    run_id: str,
    event_type: str,
    payload: object | None = None,
) -> None:
    with _SCREEN_EVENT_LOCK:
        run = _SCREEN_EVENT_RUNS.get(run_id)
        if run is None:
            return
        seq = int(run.get("next_seq") or 1)
        events = run.get("events")
        if isinstance(events, deque):
            events.append(
                {
                    "seq": seq,
                    "type": event_type,
                    "payload": _json_safe_value(payload),
                }
            )
        run["next_seq"] = seq + 1
        run["updated_at"] = datetime.now(timezone.utc).isoformat()


def _finish_screen_event_run(run_id: str, status: str) -> None:
    _append_screen_event(run_id, status, {"status": status})
    with _SCREEN_EVENT_LOCK:
        run = _SCREEN_EVENT_RUNS.get(run_id)
        if run is not None:
            run["active"] = False


def _get_screen_events(run_id: str, after_seq: int, limit: int) -> dict[str, object]:
    with _SCREEN_EVENT_LOCK:
        run = _SCREEN_EVENT_RUNS.get(run_id)
        if run is None:
            return {"run_id": run_id, "active": False, "events": []}
        events = run.get("events")
        selected = (
            [event for event in events if int(event.get("seq") or 0) > after_seq]
            if isinstance(events, deque)
            else []
        )
        return {
            "run_id": run_id,
            "active": bool(run.get("active")),
            "events": selected[: max(1, min(int(limit), 500))],
        }


def _json_safe_value(value: object) -> object:
    """Recursively coerce progress/event payloads into JSON-safe primitives."""
    if isinstance(value, dict):
        return {str(key): _json_safe_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe_value(item) for item in value]
    if isinstance(value, float):
        return 0.0 if not math.isfinite(value) else value
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "item"):
        try:
            return _json_safe_value(value.item())
        except Exception:
            pass
    try:
        if pd.isna(value):
            return 0.0
    except Exception:
        pass
    return str(value)


def _normalize_screen_disqualifiers(
    *,
    exclude_overbought: object = False,
    exclude_weak_liquidity: object = False,
    exclude_unprofitable: object = False,
) -> dict[str, bool]:
    """Return a stable set of screen-time veto flags."""
    return {
        "exclude_overbought": bool(exclude_overbought),
        "exclude_weak_liquidity": bool(exclude_weak_liquidity),
        "exclude_unprofitable": bool(exclude_unprofitable),
    }


def _recent_liquidity_snapshot(df: pd.DataFrame, bars: int = 20) -> dict[str, float]:
    """Summarize recent trading activity for viability-style disqualifiers."""
    if df is None or df.empty:
        return {
            "recent_avg_volume": 0.0,
            "recent_avg_dollar_volume": 0.0,
            "recent_zero_volume_rows": 0.0,
        }

    tail = df.tail(max(1, int(bars))).copy()
    volume_source = tail["volume"] if "volume" in tail.columns else tail.get("Volume")
    close_source = tail["close"] if "close" in tail.columns else tail.get("Close")
    volumes = pd.to_numeric(volume_source, errors="coerce").fillna(0.0)
    closes = pd.to_numeric(close_source, errors="coerce").fillna(0.0)
    return {
        "recent_avg_volume": float(volumes.mean()) if len(volumes) else 0.0,
        "recent_avg_dollar_volume": (
            float((volumes * closes).mean()) if len(volumes) else 0.0
        ),
        "recent_zero_volume_rows": float((volumes <= 0).sum()),
    }


def _match_is_weak_liquidity(df: pd.DataFrame) -> bool:
    """Treat thinly traded symbols as non-viable when requested."""
    snapshot = _recent_liquidity_snapshot(df)
    return (
        snapshot["recent_avg_volume"] < SCREEN_MIN_RECENT_AVG_VOLUME
        or snapshot["recent_avg_dollar_volume"] < SCREEN_MIN_RECENT_AVG_DOLLAR_VOLUME
        or snapshot["recent_zero_volume_rows"] > SCREEN_MAX_RECENT_ZERO_VOLUME_ROWS
    )


def _extract_ticker_net_income(info: dict[str, object]) -> float | None:
    """Read the quickest profitability fields Yahoo exposes, if available."""
    for key in ("netIncomeToCommon", "netIncomeToCommonShares", "ebitda"):
        value = _safe_float(info.get(key))
        if value is not None:
            return value
    return None


@lru_cache(maxsize=512)
def _ticker_profitability_snapshot(ticker: str) -> dict[str, object]:
    """Best-effort profitability metadata for operating companies only."""
    upper_ticker = str(ticker or "").strip().upper()
    if not upper_ticker:
        return {
            "ticker": "",
            "quote_type": "",
            "is_fund": False,
            "is_profitable": None,
        }

    try:
        info = dict(yf.Ticker(upper_ticker).info or {})
    except Exception as exc:
        logger.debug(
            "Could not load profitability metadata for %s: %s",
            upper_ticker,
            exc,
        )
        return {
            "ticker": upper_ticker,
            "quote_type": "",
            "is_fund": False,
            "is_profitable": None,
        }

    quote_type = str(
        info.get("quoteType") or info.get("quote_type") or info.get("type") or ""
    ).upper()
    is_fund = quote_type in {
        "ETF",
        "MUTUALFUND",
        "FUND",
        "INDEX",
        "MONEYMARKET",
    } or bool(info.get("fundFamily") or info.get("category"))
    profit_margins = _safe_float(info.get("profitMargins"))
    net_income = _extract_ticker_net_income(info)
    is_profitable: bool | None = None

    if not is_fund:
        if net_income is not None:
            is_profitable = net_income > 0
        elif profit_margins is not None:
            is_profitable = profit_margins > 0

    return {
        "ticker": upper_ticker,
        "quote_type": quote_type,
        "is_fund": is_fund,
        "is_profitable": is_profitable,
    }


def _match_is_disqualified(
    match: dict[str, object],
    df: pd.DataFrame,
    disqualifiers: dict[str, bool],
) -> bool:
    """Apply optional hard vetoes after a candidate match is found."""
    if disqualifiers.get("exclude_overbought"):
        rsi = _safe_float(match.get("rsi"))
        if rsi is not None and rsi > SCREEN_OVERBOUGHT_RSI_THRESHOLD:
            return True

    if disqualifiers.get("exclude_weak_liquidity") and _match_is_weak_liquidity(df):
        return True

    if disqualifiers.get("exclude_unprofitable"):
        profit_snapshot = _ticker_profitability_snapshot(str(match.get("ticker", "")))
        if (
            not bool(profit_snapshot.get("is_fund"))
            and profit_snapshot.get("is_profitable") is False
        ):
            return True

    return False


def _load_metadata_file_map(path: Path) -> dict[str, dict[str, object]]:
    """Load a ticker-to-metadata map from a config JSON file."""
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except Exception:
        return {}

    normalized: dict[str, dict[str, object]] = {}
    if isinstance(raw, dict):
        for ticker, info in raw.items():
            if isinstance(info, dict):
                payload = dict(info)
            else:
                payload = {"name": str(info)}
            payload.setdefault("name", str(ticker))
            normalized[str(ticker).upper()] = payload
    return normalized


def _set_job_progress(
    job: str | None,
    phase: str,
    pct: float = 0.0,
    label: str | None = None,
    detail: str | None = None,
    active: bool = True,
    error: str | None = None,
    payload: object | None = None,
) -> None:
    safe_pct = max(0.0, min(100.0, _finite_number(pct, 0.0)))
    with _JOB_PROGRESS_LOCK:
        _JOB_PROGRESS_STATE.update(
            {
                "job": job,
                "phase": phase,
                "label": label or str(job or "Job").replace("-", " ").title(),
                "detail": detail or "",
                "pct": safe_pct,
                "active": active,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "error": error,
                "payload": _json_safe_value(payload),
            }
        )


def _clear_job_progress(job: str | None = None) -> None:
    with _JOB_PROGRESS_LOCK:
        if job is None or _JOB_PROGRESS_STATE.get("job") == job:
            _JOB_PROGRESS_STATE.update(
                {
                    "job": None,
                    "phase": "idle",
                    "label": "Idle",
                    "detail": "",
                    "pct": 0.0,
                    "active": False,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "error": None,
                    "payload": None,
                }
            )


def _update_job_progress(state: dict[str, object]) -> None:
    """Apply a callback payload from long-running dashboard work."""
    if not isinstance(state, dict):
        return
    job = str(state.get("job") or "dashboard")
    phase = str(state.get("phase") or "working")
    pct = _safe_float(state.get("pct"), 0.0) or 0.0
    label = str(state.get("label") or "").strip() or None
    detail = str(state.get("detail") or "").strip() or None
    active = bool(state.get("active", True))
    error = state.get("error")
    payload = state.get("payload")
    _set_job_progress(
        job,
        phase,
        pct=float(pct),
        label=label,
        detail=detail,
        active=active,
        error=str(error) if error else None,
        payload=payload,
    )


def _new_backtest_race_run(strategy_names: list[str]) -> str:
    """Create a thread-safe event buffer for one backtest race run."""
    run_id = uuid.uuid4().hex
    with _BACKTEST_EVENT_LOCK:
        _BACKTEST_EVENT_RUNS[run_id] = {
            "run_id": run_id,
            "strategies": list(strategy_names),
            "events": deque(maxlen=_BACKTEST_EVENT_MAX_EVENTS),
            "next_seq": 1,
            "active": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        if len(_BACKTEST_EVENT_RUNS) > _BACKTEST_EVENT_MAX_RUNS:
            oldest = sorted(
                _BACKTEST_EVENT_RUNS.values(),
                key=lambda item: str(item.get("created_at") or ""),
            )[0]
            _BACKTEST_EVENT_RUNS.pop(str(oldest["run_id"]), None)
    return run_id


def _work_item_key(
    *,
    run_id: str,
    strategy_name: str,
    ticker: object | None = None,
    market_data_version: object | None = None,
    params: object | None = None,
) -> str:
    payload = {
        "strategy": str(strategy_name or ""),
        "ticker": str(ticker or ""),
        "market_data_version": str(market_data_version or ""),
        "params": params or {},
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


def _append_backtest_race_event(
    run_id: str,
    event_type: str,
    *,
    lane: str | None = None,
    payload: dict[str, object] | None = None,
    active: bool | None = None,
) -> dict[str, object] | None:
    """Append a sequenced race event for worker/lane consumers."""
    with _BACKTEST_EVENT_LOCK:
        run = _BACKTEST_EVENT_RUNS.get(run_id)
        if not run:
            return None
        seq = int(run.get("next_seq") or 1)
        run["next_seq"] = seq + 1
        if active is not None:
            run["active"] = bool(active)
        run["updated_at"] = datetime.now(timezone.utc).isoformat()
        event = {
            "run_id": run_id,
            "seq": seq,
            "type": str(event_type),
            "lane": lane or "",
            "payload": _json_safe_value(payload or {}),
            "ts": run["updated_at"],
        }
        events = run.get("events")
        if isinstance(events, deque):
            events.append(event)
        return event


def _get_backtest_race_events(
    run_id: str | None = None,
    *,
    after_seq: int = 0,
    limit: int = 200,
) -> dict[str, object]:
    with _BACKTEST_EVENT_LOCK:
        selected_run_id = run_id
        if not selected_run_id and _BACKTEST_EVENT_RUNS:
            latest = sorted(
                _BACKTEST_EVENT_RUNS.values(),
                key=lambda item: str(item.get("created_at") or ""),
            )[-1]
            selected_run_id = str(latest["run_id"])
        run = _BACKTEST_EVENT_RUNS.get(str(selected_run_id or ""))
        if not run:
            return {
                "run_id": selected_run_id or "",
                "active": False,
                "events": [],
                "next_seq": int(after_seq) + 1,
                "latest_seq": int(after_seq),
            }
        safe_after = max(0, int(after_seq or 0))
        safe_limit = max(1, min(int(limit or 200), 1000))
        events = [
            dict(event)
            for event in list(run.get("events") or [])
            if int(event.get("seq") or 0) > safe_after
        ][:safe_limit]
        latest_seq = int(run.get("next_seq") or 1) - 1
        return {
            "run_id": str(run["run_id"]),
            "active": bool(run.get("active")),
            "strategies": list(run.get("strategies") or []),
            "events": events,
            "next_seq": (int(events[-1]["seq"]) + 1) if events else safe_after + 1,
            "latest_seq": latest_seq,
        }


def _rank_matches(matches: list[dict]) -> list[dict]:
    """Composite breakdown-quality score, sorted descending.

    Components (min-max normalised across result set):
      Volume       40 % — higher = more conviction
      EMA 50 slope 35 % — more negative = stronger downtrend (inverted)
      Day change % 25 % — more negative = more decisive bar  (inverted)
    """
    if not matches:
        return matches

    def _minmax(vals: list[float], invert: bool = False) -> list[float]:
        mn, mx = min(vals), max(vals)
        if mx == mn:
            return [0.5] * len(vals)
        ns = [(v - mn) / (mx - mn) for v in vals]
        return [1.0 - n if invert else n for n in ns]

    vols = [m["volume"] for m in matches]
    slopes = [m.get("ema_50_slope") or 0.0 for m in matches]
    changes = [m.get("change_pct") or 0.0 for m in matches]

    vol_s = _minmax(vols)
    slope_s = _minmax(slopes, invert=True)
    change_s = _minmax(changes, invert=True)

    for i, m in enumerate(matches):
        m["score"] = round(0.40 * vol_s[i] + 0.35 * slope_s[i] + 0.25 * change_s[i], 3)

    return sorted(matches, key=lambda x: x["score"], reverse=True)


def _format_basic_screen_matches(df: pd.DataFrame) -> list[dict]:
    """Normalize simple screen rows to the shape the dashboard expects."""
    matches = []
    for _, row in df.iterrows():
        matches.append(
            {
                "ticker": row.get("ticker", "UNKNOWN"),
                "close": _safe_float(row.get("close", row.get("Close", 0)), 0.0),
                "volume": _safe_float(row.get("volume", row.get("Volume", 0)), 0.0),
                "status": "Trending",
                "return_pct": 0.0,
                "change_pct": 0.0,
                "supertrend": _safe_float(
                    row.get("supertrend", row.get("Supertrend", 0)), 0.0
                ),
                "st_lower": _safe_float(
                    row.get("st_lower", row.get("ST_Lower", 0)), 0.0
                ),
            }
        )
    return matches


# Setup templates and static files
# We can keep the same template files as Flask (Jinja2 is compatible)
templates = Jinja2Templates(directory="src/ETF_screener/dashboard/templates")
app.mount(
    "/static",
    StaticFiles(directory="src/ETF_screener/dashboard/static"),
    name="static",
)
DSLX_STRATEGY_DIRECTORY = Path(__file__).resolve().parents[3] / "strategies" / "dslx"


def get_strategies():
    """Load the active DSLX strategy catalogue."""
    return get_dslx_strategies()


def load_strategy_content(name):
    """Load the content of an active DSLX strategy file."""
    safe_name = str(name or "").removesuffix(".dslx").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", safe_name):
        return ""
    strat_path = DSLX_STRATEGY_DIRECTORY / f"{safe_name}.dslx"
    if strat_path.exists():
        return strat_path.read_text(encoding="utf-8")
    return ""


def _dslx_strategy_path(name: str) -> Path:
    """Return a safe path for a file-backed DSLX strategy."""
    safe_name = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", safe_name):
        raise HTTPException(status_code=400, detail="Invalid DSLX strategy name")
    return DSLX_STRATEGY_DIRECTORY / f"{safe_name}.dslx"


def _research_entry_interpreter(name: str) -> DSLXInterpreter:
    """Load one active saved program as a historical entry evaluator."""
    path = _dslx_strategy_path(name)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="DSLX entry strategy not found")
    try:
        return DSLXInterpreter.from_program(path.read_text(encoding="utf-8"))
    except DSLXError as exc:
        raise HTTPException(
            status_code=422, detail=f"Invalid DSLX entry strategy: {exc}"
        ) from exc


def get_dslx_strategies() -> list[str]:
    """List canonical DSLX strategy files, without mixing in legacy .dsl scripts."""
    directory = DSLX_STRATEGY_DIRECTORY
    if not directory.exists():
        return []
    return sorted(path.stem for path in directory.glob("*.dslx") if path.is_file())


def _finite_number(value: object, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return number


def _backtest_ticker_exchange_bucket(ticker: object) -> str:
    symbol = str(ticker or "").upper()
    if symbol.endswith((".ST", ".SS")):
        return "sweden"
    if symbol.endswith(".OL"):
        return "norway"
    if symbol.endswith(".CO"):
        return "denmark"
    if symbol.endswith((".DE", ".F", ".DU", ".HM", ".SG", ".BE", ".MU")):
        return "xetra"
    if symbol and "." not in symbol:
        return "nasdaq"
    return "unknown"


def _backtest_row_from_series(row: pd.Series) -> dict[str, object]:
    ticker = str(row.get("Ticker", ""))
    return {
        "ticker": ticker,
        "strategy": str(row.get("Strategy", "")),
        "exchange": _backtest_ticker_exchange_bucket(ticker),
        "quality_score": round(_finite_number(row.get("Quality Score")), 2),
        "return_pct": round(_finite_number(row.get("Return (%)")), 2),
        "win_rate_pct": round(_finite_number(row.get("Win Rate (%)")), 2),
        "profit_factor": round(_finite_number(row.get("Profit Factor")), 2),
        "sharpe": round(_finite_number(row.get("Sharpe")), 2),
        "max_dd_pct": round(_finite_number(row.get("Max DD (%)")), 2),
        "trades": int(_finite_number(row.get("Trades"), 0.0)),
        "days_since_entry": int(_finite_number(row.get("Days Since Entry"), 999.0)),
        "target_hit_rate_pct": (
            round(_finite_number(row.get("Target Hit Rate (%)")), 2)
            if pd.notna(row.get("Target Hit Rate (%)"))
            else None
        ),
        "target_entries": int(_finite_number(row.get("Target Entries"), 0.0)),
        "target_hits": int(_finite_number(row.get("Target Hits"), 0.0)),
        "target_speed_score_pct": round(
            _finite_number(row.get("Target Speed Score (%)")), 2
        ),
        "target_days_to_hit": round(
            _finite_number(row.get("Target Days To Hit"), 0.0), 2
        ),
        "target_exit_return_pct": round(
            _finite_number(row.get("Target Exit Return (%)")), 2
        ),
        "target_signal_count": int(_finite_number(row.get("Target Signal Count"), 0.0)),
        "target_unresolved_entries": int(
            _finite_number(row.get("Target Unresolved Entries"), 0.0)
        ),
    }


def _normalize_structure_profile(
    profile: object | None,
) -> dict[str, object]:
    safe_profile = profile if isinstance(profile, dict) else {}
    axes = safe_profile.get("structure_axes")
    safe_axes = axes if isinstance(axes, dict) else {}
    normalized_axes = {
        str(item["key"]): round(_finite_number(safe_axes.get(item["key"]), 0.0), 2)
        for item in BACKTEST_STRATEGY_AXIS_CATALOG
    }
    tags = safe_profile.get("structure_tags")
    safe_tags = (
        [str(tag) for tag in tags if str(tag).strip()] if isinstance(tags, list) else []
    )
    axis_order = safe_profile.get("axis_order")
    safe_axis_order = (
        [str(item) for item in axis_order if str(item).strip()]
        if isinstance(axis_order, list)
        else [str(item["key"]) for item in BACKTEST_STRATEGY_AXIS_CATALOG]
    )
    return {
        "structure_score": round(
            _finite_number(safe_profile.get("structure_score"), 0.0), 2
        ),
        "structure_axes": normalized_axes,
        "structure_tags": safe_tags,
        "axis_order": safe_axis_order,
    }


def _backtest_strategy_profile(
    strategy_name: str, dsl_content: str | None = None
) -> dict[str, object]:
    content = (
        dsl_content if dsl_content is not None else load_strategy_content(strategy_name)
    )
    return _normalize_structure_profile(parse_strategy_structure_profile(content))


def _backtest_ticker_result_from_series(
    row: pd.Series,
    *,
    completed: int,
    total: int,
) -> dict[str, object]:
    return {
        "ticker": str(row.get("Ticker", "")),
        "completed": int(completed),
        "total": int(total),
        "return_pct": round(_finite_number(row.get("Return (%)")), 2),
        "win_rate_pct": round(_finite_number(row.get("Win Rate (%)")), 2),
        "profit_factor": round(_finite_number(row.get("Profit Factor")), 2),
        "sharpe": round(_finite_number(row.get("Sharpe")), 2),
        "max_dd_pct": round(_finite_number(row.get("Max DD (%)")), 2),
        "trades": int(_finite_number(row.get("Trades"), 0.0)),
        "quality_score": round(_finite_number(row.get("Quality Score")), 2),
        "days_since_entry": int(_finite_number(row.get("Days Since Entry"), 999.0)),
    }


def _trade_rows_for_summary(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    if "Trades" not in df.columns:
        return df
    trade_mask = pd.to_numeric(df["Trades"], errors="coerce").fillna(0) > 0
    trade_rows = df.loc[trade_mask].copy()
    return trade_rows if not trade_rows.empty else df


def _trade_count_for_summary(df: pd.DataFrame) -> int:
    if df is None or df.empty or "Trades" not in df.columns:
        return 0
    trade_mask = pd.to_numeric(df["Trades"], errors="coerce").fillna(0) > 0
    trade_rows = df.loc[trade_mask].copy()
    trades = pd.to_numeric(trade_rows["Trades"], errors="coerce").fillna(0)
    return int(max(0, round(float(trades.sum()))))


def _target_quality_summary(
    df: pd.DataFrame,
    *,
    target_return_pct: float | None = None,
    target_horizon_days: int | None = None,
) -> dict[str, object]:
    """Aggregate overlapping trigger-window outcomes with a Wilson interval."""

    def numeric_column(name: str) -> pd.Series:
        if df is None or df.empty or name not in df.columns:
            return pd.Series(dtype=float)
        return pd.to_numeric(df[name], errors="coerce").fillna(0.0)

    def flattened_numeric_values(name: str) -> list[float]:
        if df is None or df.empty or name not in df.columns:
            return []
        values: list[float] = []
        for item in df[name]:
            candidates = (
                list(item)
                if isinstance(item, (list, tuple, np.ndarray, pd.Series))
                else []
            )
            for candidate in candidates:
                value = _finite_number(candidate, math.nan)
                if math.isfinite(value):
                    values.append(value)
        return values

    entry_values = numeric_column("Target Entries")
    entries = int(entry_values.sum())
    hits = int(numeric_column("Target Hits").sum())
    unresolved = int(numeric_column("Target Unresolved Entries").sum())
    signal_count = int(numeric_column("Target Signal Count").sum())
    speed_values = numeric_column("Target Speed Score (%)")
    speed_total = float((speed_values * entry_values).sum())
    exact_hit_days = flattened_numeric_values("Target Hit Days")
    hit_days = pd.Series(exact_hit_days, dtype=float)
    if hit_days.empty:
        hit_days = numeric_column("Target Days To Hit")
        hit_days = hit_days[hit_days > 0]
    exact_returns = flattened_numeric_values("Target Exit Returns (%)")
    completed_returns = pd.Series(exact_returns, dtype=float)
    if completed_returns.empty:
        completed_returns = numeric_column("Target Exit Return (%)")
        if not completed_returns.empty and not entry_values.empty:
            completed_returns = completed_returns.loc[entry_values > 0]

    hit_rate = (hits * 100.0 / entries) if entries else None
    speed_score = (speed_total / entries) if entries else None
    median_days = float(hit_days.median()) if not hit_days.empty else None
    avg_exit_return = (
        float(completed_returns.mean())
        if entries and not completed_returns.empty
        else None
    )

    confidence_low = None
    confidence_high = None
    if entries:
        z = 1.96
        probability = hits / entries
        denominator = 1.0 + (z * z / entries)
        center = (probability + (z * z / (2.0 * entries))) / denominator
        margin = (
            z
            * math.sqrt(
                (probability * (1.0 - probability) / entries)
                + (z * z / (4.0 * entries * entries))
            )
            / denominator
        )
        confidence_low = max(0.0, (center - margin) * 100.0)
        confidence_high = min(100.0, (center + margin) * 100.0)

    return {
        "target_hit_rate_pct": round(hit_rate, 2) if hit_rate is not None else None,
        "target_speed_score_pct": (
            round(speed_score, 2) if speed_score is not None else None
        ),
        "target_median_days": (
            round(median_days, 2) if median_days is not None else None
        ),
        "target_confidence_low_pct": (
            round(confidence_low, 2) if confidence_low is not None else None
        ),
        "target_confidence_high_pct": (
            round(confidence_high, 2) if confidence_high is not None else None
        ),
        "target_avg_exit_return_pct": (
            round(avg_exit_return, 2) if avg_exit_return is not None else None
        ),
        "target_entries": entries,
        "target_hits": hits,
        "target_unresolved_entries": unresolved,
        "target_signal_count": signal_count,
        "target_ticker_count": (
            int(df.loc[entry_values > 0, "Ticker"].nunique())
            if "Ticker" in df.columns and not entry_values.empty
            else 0
        ),
        "target_return_pct": target_return_pct,
        "target_horizon_days": target_horizon_days,
        "target_one_trade_per_ticker": False,
        "target_overlapping_windows": True,
        "target_entry_timing": "next_open",
    }


def _backtest_strategy_summary_from_frame(
    strategy_name: str,
    df: pd.DataFrame,
    *,
    index: int,
    status: str = "done",
    progress_pct: float = 100.0,
    detail: str = "",
    structure_profile: dict[str, object] | None = None,
) -> dict[str, object]:
    count = int(len(df))
    ticker_count = (
        int(df["Ticker"].nunique()) if not df.empty and "Ticker" in df.columns else 0
    )
    if df.empty:
        trade_rows = df
    elif "Trades" in df.columns:
        trade_mask = pd.to_numeric(df["Trades"], errors="coerce").fillna(0) > 0
        trade_rows = df.loc[trade_mask].copy()
    else:
        trade_rows = df.copy()
    scored_tickers = (
        int(trade_rows["Ticker"].nunique())
        if not trade_rows.empty and "Ticker" in trade_rows.columns
        else int(len(trade_rows))
    )
    no_trade_tickers = max(0, ticker_count - scored_tickers)

    quality_series = (
        trade_rows["Quality Score"]
        if not trade_rows.empty and "Quality Score" in trade_rows.columns
        else pd.Series(dtype=float)
    )
    return_series = (
        trade_rows["Return (%)"]
        if not trade_rows.empty and "Return (%)" in trade_rows.columns
        else pd.Series(dtype=float)
    )
    sharpe_series = (
        trade_rows["Sharpe"]
        if not trade_rows.empty and "Sharpe" in trade_rows.columns
        else pd.Series(dtype=float)
    )
    win_rate_series = (
        trade_rows["Win Rate (%)"]
        if not trade_rows.empty and "Win Rate (%)" in trade_rows.columns
        else pd.Series(dtype=float)
    )
    profit_factor_series = (
        trade_rows["Profit Factor"]
        if not trade_rows.empty and "Profit Factor" in trade_rows.columns
        else pd.Series(dtype=float)
    )
    max_dd_series = (
        trade_rows["Max DD (%)"]
        if not trade_rows.empty and "Max DD (%)" in trade_rows.columns
        else pd.Series(dtype=float)
    )

    best_quality = _finite_number(
        quality_series.max() if not quality_series.empty else 0.0
    )
    avg_quality = _finite_number(
        quality_series.mean() if not quality_series.empty else 0.0
    )
    avg_return = _finite_number(
        return_series.mean() if not return_series.empty else 0.0
    )
    median_return = _finite_number(
        return_series.median() if not return_series.empty else 0.0
    )
    median_max_dd = _finite_number(
        max_dd_series.median() if not max_dd_series.empty else 0.0
    )
    avg_sharpe = _finite_number(
        sharpe_series.mean() if not sharpe_series.empty else 0.0
    )
    avg_win_rate = _finite_number(
        win_rate_series.mean() if not win_rate_series.empty else 0.0
    )
    avg_profit_factor = _finite_number(
        profit_factor_series.mean() if not profit_factor_series.empty else 0.0
    )
    avg_max_dd = _finite_number(
        max_dd_series.mean() if not max_dd_series.empty else 0.0
    )
    best_ticker = ""
    best_return = _finite_number(
        return_series.max() if not return_series.empty else 0.0
    )
    if (
        not trade_rows.empty
        and "Ticker" in trade_rows.columns
        and "Return (%)" in trade_rows.columns
    ):
        best_idx = pd.to_numeric(trade_rows["Return (%)"], errors="coerce").idxmax()
        if pd.notna(best_idx):
            best_ticker = str(trade_rows.loc[best_idx, "Ticker"])

    normalized_profile = _normalize_structure_profile(structure_profile)
    target_quality = _target_quality_summary(df)

    return {
        "strategy": strategy_name,
        "index": int(index),
        "status": status,
        "progress_pct": round(max(0.0, min(100.0, float(progress_pct))), 2),
        "detail": detail,
        "count": count,
        "ticker_count": ticker_count,
        "processed_tickers": ticker_count,
        "scored_tickers": scored_tickers,
        "no_trade_tickers": no_trade_tickers,
        "error_tickers": 0,
        "completed_tickers": ticker_count,
        "total_tickers": ticker_count,
        "last_ticker": "",
        "best_ticker": best_ticker,
        "best_return_pct": round(best_return, 2),
        "trades": _trade_count_for_summary(df),
        "quality_score": round(best_quality, 2),
        "avg_quality_score": round(avg_quality, 2),
        "return_pct": round(avg_return, 2),
        "median_return_pct": round(median_return, 2),
        "median_max_dd_pct": round(median_max_dd, 2),
        "sharpe": round(avg_sharpe, 2),
        "win_rate_pct": round(avg_win_rate, 2),
        "profit_factor": round(avg_profit_factor, 2),
        "max_dd_pct": round(avg_max_dd, 2),
        "speed_score": round(avg_quality, 2),
        **target_quality,
        "structure_score": normalized_profile["structure_score"],
        "structure_axes": normalized_profile["structure_axes"],
        "structure_tags": normalized_profile["structure_tags"],
        "axis_order": normalized_profile["axis_order"],
    }


def _empty_backtest_live_stats() -> dict[str, object]:
    return {
        "completed": 0,
        "total": 0,
        "scored": 0,
        "no_trade": 0,
        "errors": 0,
        "return_sum": 0.0,
        "quality_sum": 0.0,
        "sharpe_sum": 0.0,
        "win_rate_sum": 0.0,
        "profit_factor_sum": 0.0,
        "max_dd_sum": 0.0,
        "trades_sum": 0.0,
        "best_return": None,
        "best_ticker": "",
        "last_ticker": "",
    }


def _backtest_live_quality_score(
    return_pct: float,
    win_rate_pct: float,
    sharpe: float,
    max_dd_pct: float,
    trades: float,
) -> float:
    return _finite_number(
        return_pct
        * (win_rate_pct / 100.0)
        * (sharpe + 1.0)
        / ((1.0 + trades / 100.0) * (1.0 + max_dd_pct / 10.0))
    )


def _apply_backtest_live_ticker_result(
    lane: dict[str, object],
    stats: dict[str, object],
    ticker_result: object,
) -> None:
    if not isinstance(ticker_result, dict):
        return

    completed = int(_finite_number(ticker_result.get("completed"), 0.0))
    total = int(_finite_number(ticker_result.get("total"), 0.0))
    ticker = str(ticker_result.get("ticker") or "").strip()
    stats["completed"] = max(int(stats.get("completed") or 0), completed)
    stats["total"] = max(int(stats.get("total") or 0), total)
    if ticker:
        stats["last_ticker"] = ticker

    processed = int(stats.get("completed") or 0)
    total_tickers = int(stats.get("total") or 0)
    scored = int(stats.get("scored") or 0)
    no_trade = int(stats.get("no_trade") or 0)
    errors = int(stats.get("errors") or 0)

    def _update_lane_counters() -> None:
        lane.update(
            {
                "ticker_count": total_tickers,
                "processed_tickers": processed,
                "completed_tickers": processed,
                "total_tickers": total_tickers,
                "scored_tickers": scored,
                "no_trade_tickers": no_trade,
                "error_tickers": errors,
                "count": scored,
                "last_ticker": ticker or str(stats.get("last_ticker") or ""),
            }
        )

    if ticker_result.get("error"):
        stats["errors"] = errors + 1
        errors = int(stats.get("errors") or 0)
        _update_lane_counters()
        return

    return_pct = _finite_number(ticker_result.get("return_pct"), 0.0)
    win_rate_pct = _finite_number(ticker_result.get("win_rate_pct"), 0.0)
    profit_factor = _finite_number(ticker_result.get("profit_factor"), 0.0)
    sharpe = _finite_number(ticker_result.get("sharpe"), 0.0)
    max_dd_pct = _finite_number(ticker_result.get("max_dd_pct"), 0.0)
    trades = _finite_number(ticker_result.get("trades"), 0.0)
    if trades <= 0:
        stats["no_trade"] = no_trade + 1
        no_trade = int(stats.get("no_trade") or 0)
        _update_lane_counters()
        return

    scored = int(stats.get("scored") or 0) + 1
    quality_score = _finite_number(ticker_result.get("quality_score"), math.nan)
    if not math.isfinite(quality_score):
        quality_score = _backtest_live_quality_score(
            return_pct, win_rate_pct, sharpe, max_dd_pct, trades
        )

    stats["scored"] = scored
    stats["return_sum"] = float(stats.get("return_sum") or 0.0) + return_pct
    stats["quality_sum"] = float(stats.get("quality_sum") or 0.0) + quality_score
    stats["sharpe_sum"] = float(stats.get("sharpe_sum") or 0.0) + sharpe
    stats["win_rate_sum"] = float(stats.get("win_rate_sum") or 0.0) + win_rate_pct
    stats["profit_factor_sum"] = (
        float(stats.get("profit_factor_sum") or 0.0) + profit_factor
    )
    stats["max_dd_sum"] = float(stats.get("max_dd_sum") or 0.0) + max_dd_pct
    stats["trades_sum"] = float(stats.get("trades_sum") or 0.0) + trades

    best_return = stats.get("best_return")
    if best_return is None or return_pct > float(best_return):
        stats["best_return"] = return_pct
        stats["best_ticker"] = ticker

    lane.update(
        {
            "count": scored,
            "ticker_count": total_tickers,
            "processed_tickers": processed,
            "completed_tickers": processed,
            "total_tickers": total_tickers,
            "scored_tickers": scored,
            "no_trade_tickers": no_trade,
            "error_tickers": errors,
            "last_ticker": ticker,
            "best_ticker": str(stats.get("best_ticker") or ""),
            "best_return_pct": round(_finite_number(stats.get("best_return")), 2),
            "return_pct": round(float(stats["return_sum"]) / scored, 2),
            "quality_score": round(float(stats["quality_sum"]) / scored, 2),
            "avg_quality_score": round(float(stats["quality_sum"]) / scored, 2),
            "sharpe": round(float(stats["sharpe_sum"]) / scored, 2),
            "win_rate_pct": round(float(stats["win_rate_sum"]) / scored, 2),
            "profit_factor": round(float(stats["profit_factor_sum"]) / scored, 2),
            "max_dd_pct": round(float(stats["max_dd_sum"]) / scored, 2),
            "trades": int(max(0, round(float(stats["trades_sum"])))),
            "speed_score": round(float(stats["quality_sum"]) / scored, 2),
        }
    )


def _backtest_race_payload(
    strategy_names: list[str],
    strategy_summaries: list[dict[str, object]],
    *,
    run_id: str | None = None,
    active_strategy: str | None,
    completed: int,
    total: int,
    pct: float,
    phase: str,
    detail: str,
    work_completed: int | None = None,
    work_total: int | None = None,
    ticker_count: int | None = None,
) -> dict[str, object]:
    return {
        "run_id": run_id or "",
        "selected_strategies": list(strategy_names),
        "active_strategy": active_strategy or "",
        "completed": int(completed),
        "total": int(total),
        "work_completed": int(work_completed if work_completed is not None else 0),
        "work_total": int(work_total if work_total is not None else 0),
        "ticker_count": int(ticker_count if ticker_count is not None else 0),
        "strategy_count": int(len(strategy_names)),
        "pct": round(max(0.0, min(100.0, float(pct))), 2),
        "phase": phase,
        "detail": detail,
        "lanes": [
            {
                **lane,
            }
            for lane in strategy_summaries
        ],
    }


def _evaluate_strategy_frame(**kwargs) -> pd.DataFrame:
    signature = inspect.signature(evaluate_strategies)
    accepts_kwargs = any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in signature.parameters.values()
    )
    filtered = (
        kwargs
        if accepts_kwargs
        else {k: v for k, v in kwargs.items() if k in signature.parameters}
    )
    return evaluate_strategies(**filtered)


def _parse_strategy_selection(strategies: Optional[str]) -> list[str]:
    return [
        item.strip()
        for item in re.split(r"[\s,;]+", str(strategies or ""))
        if item.strip()
    ]


def _backtest_matrix_worker_plan(total_strategies: int) -> tuple[int, int]:
    """Bound nested backtest parallelism so "all strategies" stays stable."""
    safe_total = max(1, int(total_strategies))
    cpu_budget = max(1, min(os.cpu_count() or 4, 8))
    strategy_concurrency = min(safe_total, max(1, min(4, cpu_budget)))
    if safe_total == 1:
        ticker_workers = min(4, cpu_budget)
    else:
        ticker_workers = max(
            1,
            min(4, cpu_budget // max(1, strategy_concurrency)),
        )
    return strategy_concurrency, ticker_workers


@lru_cache(maxsize=4)
def _cached_dashboard_tickers(
    db_path: str, latest_market_date: str | None
) -> tuple[str, ...]:
    """Cache the home-page ticker list until market data advances."""
    blacklist = _cached_blacklist_tickers()
    with MarketDatabase(db_path=db_path) as db:
        conn = db._get_connection()
        tickers = pd.read_sql_query(
            "SELECT DISTINCT ticker FROM etf_data ORDER BY ticker", conn
        )["ticker"].tolist()
        metadata_tickers: set[str] = set()
        for etf_path in (
            XETRA_METADATA_PATH,
            SWEDEN_METADATA_PATH,
            NORWAY_METADATA_PATH,
            DENMARK_METADATA_PATH,
            NASDAQ_METADATA_PATH,
            LEGACY_ETFS_METADATA_PATH,
        ):
            metadata_tickers.update(_load_metadata_file_map(etf_path).keys())
        tickers = sorted({str(ticker).upper() for ticker in tickers} | metadata_tickers)
        return tuple(
            str(ticker) for ticker in tickers if str(ticker).upper() not in blacklist
        )


@lru_cache(maxsize=4)
def _cached_dashboard_universe(
    db_path: str, latest_market_date: str | None
) -> tuple[dict[str, object], ...]:
    """Cache the list-builder ticker universe with metadata until market data advances."""
    tickers = _cached_dashboard_tickers(db_path, latest_market_date)
    metadata_map = _cached_etf_metadata_map()
    db_metadata: dict[str, dict[str, object]] = {}

    if tickers:
        with MarketDatabase(db_path=db_path) as db:
            conn = db._get_connection()
            metadata_df = pd.read_sql_query(
                "SELECT ticker, name, issuer, asset_class, region, source FROM etf_metadata",
                conn,
            )
        db_metadata = {
            str(row.get("ticker", "")).upper(): {
                "name": row.get("name"),
                "issuer": row.get("issuer"),
                "asset_class": row.get("asset_class"),
                "region": row.get("region"),
                "source": row.get("source"),
            }
            for _, row in metadata_df.iterrows()
            if str(row.get("ticker", "")).strip()
        }

    nasdaq_focus = load_nasdaq_focus()
    nasdaq_symbols = set(_load_metadata_file_map(NASDAQ_METADATA_PATH)) | (
        nasdaq_focus or set()
    )
    items: list[dict[str, object]] = []
    for ticker in tickers:
        upper_ticker = str(ticker).upper()
        db_info = db_metadata.get(upper_ticker, {})
        fallback_info = metadata_map.get(upper_ticker, {})
        source_hint = str(
            db_info.get("source") or fallback_info.get("source") or ""
        ).lower()
        exchange = _backtest_ticker_exchange_bucket(upper_ticker)
        if exchange not in {"sweden", "norway", "denmark"}:
            if upper_ticker in nasdaq_symbols:
                exchange = "nasdaq"
            elif "sweden" in source_hint:
                exchange = "sweden"
            elif "nasdaq" in source_hint or "nasdaqlisted.txt" in source_hint:
                exchange = "nasdaq"
            elif "xetra" in source_hint or "etfs.json" in source_hint:
                exchange = "xetra"

        name = (
            str(
                db_info.get("name") or fallback_info.get("name") or upper_ticker
            ).strip()
            or upper_ticker
        )
        if (
            exchange == "nasdaq"
            and nasdaq_focus is not None
            and upper_ticker not in nasdaq_focus
        ):
            continue
        items.append(
            {
                "ticker": upper_ticker,
                "name": name,
                "label": name,
                "issuer": str(
                    db_info.get("issuer") or fallback_info.get("issuer") or ""
                ).strip(),
                "asset_class": str(
                    db_info.get("asset_class") or fallback_info.get("asset_class") or ""
                ).strip(),
                "region": str(
                    db_info.get("region") or fallback_info.get("region") or ""
                ).strip(),
                "exchange": exchange,
            }
        )
    return tuple(items)


@lru_cache(maxsize=1)
def _cached_etf_metadata_map() -> dict[str, dict[str, object]]:
    """Load metadata from the tracked market catalogues."""
    normalized: dict[str, dict[str, object]] = {}
    for etf_path in (
        XETRA_METADATA_PATH,
        SWEDEN_METADATA_PATH,
        NORWAY_METADATA_PATH,
        DENMARK_METADATA_PATH,
        NASDAQ_METADATA_PATH,
        LEGACY_ETFS_METADATA_PATH,
    ):
        normalized.update(_load_metadata_file_map(etf_path))
    return normalized


@lru_cache(maxsize=1)
def _cached_blacklist_tickers() -> set[str]:
    """Load the configured blacklist once for dashboard universe filtering."""
    if not BLACKLIST_PATH.exists():
        return set()
    try:
        with open(BLACKLIST_PATH, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except Exception:
        return set()

    if isinstance(raw, dict):
        return {str(ticker).upper() for ticker in raw.keys()}
    if isinstance(raw, list):
        return {str(ticker).upper() for ticker in raw}
    return set()


@lru_cache(maxsize=8)
def _cached_screen_universe(
    db_path: str, latest_market_date: str | None
) -> tuple[str, ...]:
    """Cache the expensive ticker-universe query until market data advances."""
    blacklist = _cached_blacklist_tickers()
    with MarketDatabase(db_path=db_path) as db:
        conn = db._get_connection()
        universe_query = """
            WITH agg AS (
                SELECT
                    ticker,
                    MAX(date) AS last_date,
                    COUNT(*) AS total_rows,
                    SUM(CASE WHEN volume > 0 THEN 1 ELSE 0 END) AS nonzero_volume_rows
                FROM etf_data
                GROUP BY ticker
            )
            SELECT ticker
            FROM agg
            WHERE total_rows >= 50
              AND nonzero_volume_rows >= 10
              AND last_date >= date('now', '-180 day')
              AND (
                  SELECT COUNT(*)
                  FROM (
                      SELECT volume
                      FROM etf_data AS recent
                      WHERE recent.ticker = agg.ticker
                      ORDER BY date DESC
                      LIMIT 30
                  )
              ) >= 10
              AND (
                  SELECT COUNT(*)
                  FROM (
                      SELECT volume
                      FROM etf_data AS recent
                      WHERE recent.ticker = agg.ticker
                      ORDER BY date DESC
                      LIMIT 30
                  ) AS recent_30
                  WHERE recent_30.volume = 0
              ) < 2
        """
        universe_df = pd.read_sql_query(universe_query, conn)
        return tuple(
            sorted(
                str(ticker).upper()
                for ticker in universe_df["ticker"].tolist()
                if str(ticker).upper() not in blacklist
            )
        )


@lru_cache(maxsize=8)
def _cached_backtest_universe(
    db_path: str, latest_market_date: str | None
) -> tuple[str, ...]:
    """Cache the raw backtest ticker universe until market data advances."""
    blacklist = _cached_blacklist_tickers()
    with MarketDatabase(db_path=db_path) as db:
        conn = db._get_connection()
        tickers = pd.read_sql_query(
            "SELECT DISTINCT ticker FROM etf_data ORDER BY ticker", conn
        )["ticker"].tolist()
    return tuple(
        str(ticker).upper()
        for ticker in tickers
        if str(ticker).upper() not in blacklist
    )


def _screen_exports_dir() -> Path:
    SCREEN_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    return SCREEN_EXPORTS_DIR


def _backtest_exports_dir() -> Path:
    BACKTEST_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    return BACKTEST_EXPORTS_DIR


def _research_exports_dir() -> Path:
    RESEARCH_EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    return RESEARCH_EXPORTS_DIR


def _write_sliding_window_research_csv(df: pd.DataFrame) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = _research_exports_dir() / f"sliding_window_research_{timestamp}.csv"
    frame = df.copy() if df is not None else pd.DataFrame(columns=RESEARCH_COLUMNS)
    frame.to_csv(csv_path, index=False, float_format="%.8f")
    return csv_path


def _build_backtest_export_frame(df: pd.DataFrame) -> pd.DataFrame:
    columns = [
        "Ticker",
        "Strategy",
        "Return (%)",
        "Win Rate (%)",
        "Profit Factor",
        "Sharpe",
        "Max DD (%)",
        "Trades",
        "Days Since Entry",
        "Quality Score",
    ]
    if df is None or df.empty:
        return pd.DataFrame(columns=columns)
    frame = df.copy()
    if "df" in frame.columns:
        frame = frame.drop(columns=["df"])
    ordered = [column for column in columns if column in frame.columns]
    extras = [column for column in frame.columns if column not in ordered]
    return frame[ordered + extras]


def _write_backtest_results_csv(
    df: pd.DataFrame,
    *,
    label: str = "backtest",
) -> Path:
    export_dir = _backtest_exports_dir()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_label = re.sub(r"[^A-Za-z0-9._-]+", "_", label or "backtest").strip("_")
    csv_path = export_dir / f"{safe_label or 'backtest'}_{timestamp}.csv"
    frame = _build_backtest_export_frame(df)
    frame.to_csv(csv_path, index=False, float_format="%.2f")
    return csv_path


def _build_top_matches_export_frame(
    matches: list[dict[str, object]],
    *,
    strategy_name: str = "",
    scan_scope: str = "",
    exchange: str = "",
    ticker_list: str = "",
) -> pd.DataFrame:
    """Convert screen matches into a stable CSV layout."""
    rows: list[dict[str, object]] = []
    for idx, match in enumerate(matches, start=1):
        rows.append(
            {
                "rank": idx,
                "ticker": str(match.get("ticker") or "").upper(),
                "status": str(match.get("status") or ""),
                "close": _safe_float(match.get("close"), 0.0),
                "volume": _safe_float(match.get("volume"), 0.0),
                "return_pct": _safe_float(match.get("return_pct"), 0.0),
                "change_pct": _safe_float(match.get("change_pct"), 0.0),
                "ema_50_slope": _safe_float(match.get("ema_50_slope"), 0.0),
                "days_since_entry": int(match.get("days_since_entry") or 0),
                "score": _safe_float(match.get("score"), 0.0),
                "strategy": strategy_name,
                "scan_scope": scan_scope,
                "exchange": exchange,
                "ticker_list": ticker_list,
            }
        )
    return pd.DataFrame(rows)


def _export_top_matches_to_google_drive(
    matches: list[dict[str, object]],
    *,
    strategy_name: str = "",
    scan_scope: str = "",
    exchange: str = "",
    ticker_list: str = "",
    disqualifiers: dict[str, bool] | None = None,
) -> dict[str, object]:
    """Create a native Google Sheet in the configured auto-export folder."""
    frame = _build_top_matches_export_frame(
        matches,
        strategy_name=strategy_name,
        scan_scope=scan_scope,
        exchange=exchange,
        ticker_list=ticker_list,
    )
    normalized_disqualifiers = _normalize_screen_disqualifiers(**(disqualifiers or {}))
    exported_at = datetime.now()
    title = build_screen_google_sheet_title(
        strategy_name=strategy_name,
        scan_scope=scan_scope,
        exchange=exchange,
        ticker_list=ticker_list,
        disqualifiers=normalized_disqualifiers,
        exported_at=exported_at,
    )
    metadata_rows = [
        ["setting", "value"],
        ["strategy_name", str(strategy_name or "Top Matches")],
        ["scan_scope", str(scan_scope or "")],
        ["exchange", str(exchange or "")],
        ["ticker_list", str(ticker_list or "")],
        ["match_count", int(len(matches))],
        [
            "exclude_overbought",
            bool(normalized_disqualifiers["exclude_overbought"]),
        ],
        [
            "exclude_weak_liquidity",
            bool(normalized_disqualifiers["exclude_weak_liquidity"]),
        ],
        [
            "exclude_unprofitable",
            bool(normalized_disqualifiers["exclude_unprofitable"]),
        ],
        ["exported_at", exported_at.strftime("%Y-%m-%dT%H:%M:%S")],
    ]
    exporter = GoogleSheetsDriveExporter.from_env()
    result = exporter.export_frame(
        frame,
        title=title,
        metadata_rows=metadata_rows,
    )
    result["match_count"] = len(matches)
    return result


def _write_top_matches_csv(
    matches: list[dict[str, object]],
    *,
    strategy_name: str = "",
    scan_scope: str = "",
    exchange: str = "",
    ticker_list: str = "",
) -> Path:
    export_dir = _screen_exports_dir()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_strategy = (
        re.sub(r"[^A-Za-z0-9._-]+", "_", strategy_name or "screen").strip("_")
        or "screen"
    )
    csv_path = export_dir / f"top_matches_{safe_strategy}_{timestamp}.csv"
    frame = _build_top_matches_export_frame(
        matches,
        strategy_name=strategy_name,
        scan_scope=scan_scope,
        exchange=exchange,
        ticker_list=ticker_list,
    )
    frame.to_csv(csv_path, index=False)
    return csv_path


def _normalize_market_source(value: object | None) -> str:
    cleaned = str(value or "xetra").strip().lower()
    if cleaned in {"nasdaq", "us", "usa", "us_stocks", "us-stocks"}:
        return "nasdaq"
    if cleaned in {"sweden", "stockholm", "stockholms", "se", "ss", "st"}:
        return "sweden"
    if cleaned in {"norway", "oslo", "no", "ol"}:
        return "norway"
    if cleaned in {"denmark", "copenhagen", "dk", "co"}:
        return "denmark"
    if cleaned in {"list", "chosen", "chosen_list", "custom"}:
        return "list"
    if cleaned in {"all_lists", "alllists", "all list", "all lists"}:
        return "list"
    if cleaned in {"all", "all_markets", "all-markets", "all_markets"}:
        return "all"
    if cleaned in {"xetra", "germany", "de", "exchange"}:
        return "xetra"
    return "xetra"


def _market_source_config(source: object | None) -> tuple[Path, str]:
    normalized = _normalize_market_source(source)
    if normalized == "nasdaq":
        return NASDAQ_METADATA_PATH, "active"
    if normalized == "sweden":
        return SWEDEN_METADATA_PATH, "active"
    if normalized == "norway":
        return NORWAY_METADATA_PATH, "active"
    if normalized == "denmark":
        return DENMARK_METADATA_PATH, "active"
    if normalized == "list":
        return CUSTOM_TICKER_LIST_CONFIG_PATH, "active"
    return XETRA_METADATA_PATH, "active"


@lru_cache(maxsize=8)
def _load_continuous_match_csv(
    csv_path: str, _mtime_ns: int
) -> tuple[dict[str, object], ...]:
    """Parse one atomically published match snapshot per file revision."""
    frame = pd.read_csv(csv_path, dtype=str, keep_default_na=False)
    missing = set(CONTINUOUS_MATCH_COLUMNS) - set(frame.columns)
    if missing:
        raise ValueError(
            "Continuous match CSV is missing columns: " + ", ".join(sorted(missing))
        )
    if not frame.empty and set(frame["schema_version"]) != {
        CONTINUOUS_MATCH_SCHEMA_VERSION
    }:
        raise ValueError("Continuous match CSV uses an unsupported schema version")

    numeric_columns = {
        "entry_price",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "rsi",
    }
    records: list[dict[str, object]] = []
    for row_number, raw in enumerate(frame.to_dict(orient="records"), start=2):
        item: dict[str, object] = dict(raw)
        for column in ("entry_date", "ticker", "strategy", "job_name", "scan_scope"):
            if not str(item.get(column, "")).strip():
                raise ValueError(
                    f"Continuous match CSV row {row_number} has an empty {column}"
                )
        entry_date = pd.to_datetime(item["entry_date"], errors="coerce")
        if pd.isna(entry_date):
            raise ValueError(
                f"Continuous match CSV row {row_number} has an invalid entry_date"
            )
        for column in numeric_columns:
            text_value = str(item.get(column, "")).strip()
            if not text_value:
                item[column] = None
                continue
            numeric_value = pd.to_numeric(text_value, errors="coerce")
            if pd.isna(numeric_value):
                raise ValueError(
                    f"Continuous match CSV row {row_number} has an invalid {column}"
                )
            item[column] = float(numeric_value)
        age_value = pd.to_numeric(item.get("signal_age"), errors="coerce")
        if (
            pd.isna(age_value)
            or float(age_value) < 0
            or not float(age_value).is_integer()
        ):
            raise ValueError(
                f"Continuous match CSV row {row_number} has an invalid signal_age"
            )
        age = int(age_value)
        item["signal_age"] = age
        item.update(
            {
                "timestamp": item.get("entry_date"),
                "age": age,
                "days_since_entry": age,
            }
        )
        try:
            candles = json.loads(str(item.pop("candles_json", "[]")))
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Continuous match CSV row {row_number} has invalid candles_json"
            ) from exc
        if not isinstance(candles, list):
            raise ValueError(
                f"Continuous match CSV row {row_number} candles_json must be a list"
            )
        item["candles"] = candles
        records.append(item)
    return tuple(records)


def _continuous_snapshot_payload(
    *, strategy: str | None = None, scan_scope: str | None = None
) -> dict[str, object]:
    """Return the configured precomputed match snapshot without running work."""
    config = load_runner_config(CONTINUOUS_RUNNER_CONFIG_PATH)
    csv_path = config.matches_csv
    if not csv_path.exists():
        return {
            "state": "unavailable",
            "is_stale": True,
            "matches": [],
            "total_candidates": 0,
            "detail": "The continuous runner has not published a match CSV yet",
        }
    all_rows = list(
        _load_continuous_match_csv(str(csv_path), csv_path.stat().st_mtime_ns)
    )
    available_strategies = sorted(
        {
            str(row.get("strategy"))
            for row in all_rows
            if str(row.get("strategy", "")).strip()
        }
    )
    available_scopes = sorted(
        {
            str(row.get("scan_scope"))
            for row in all_rows
            if str(row.get("scan_scope", "")).strip()
        }
    )
    rows = list(all_rows)
    normalized_strategy = str(strategy or "").strip().lower()
    normalized_scope = str(scan_scope or "").strip().lower()
    if normalized_strategy:
        rows = [
            row
            for row in rows
            if normalized_strategy
            in {
                str(row.get("strategy", "")).lower(),
                str(row.get("job_name", "")).lower(),
            }
        ]
    if normalized_scope:
        rows = [
            row
            for row in rows
            if str(row.get("scan_scope", "")).lower() == normalized_scope
        ]

    status: dict[str, object] = {}
    if config.status_json.exists():
        try:
            parsed = json.loads(config.status_json.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                status = parsed
        except (OSError, json.JSONDecodeError):
            status = {}
    scan_times = [
        pd.to_datetime(row.get("scan_time"), errors="coerce", utc=True) for row in rows
    ]
    latest_scan = max((value for value in scan_times if pd.notna(value)), default=None)
    status_scan = pd.to_datetime(
        status.get("last_successful_cycle"), errors="coerce", utc=True
    )
    snapshot_time = (
        latest_scan
        if latest_scan is not None
        else (status_scan if pd.notna(status_scan) else None)
    )
    stale_after = config.cycle_interval_seconds * 2
    age_seconds = (
        (pd.Timestamp.now(tz="UTC") - snapshot_time).total_seconds()
        if snapshot_time is not None
        else None
    )
    is_stale = (
        age_seconds is None
        or age_seconds > stale_after
        or str(status.get("phase", "")).lower() in {"failed", "degraded"}
    )
    state = "empty" if not rows else ("stale" if is_stale else "current")
    return {
        "state": state,
        "is_stale": is_stale,
        "matches": rows,
        "total_candidates": len(rows),
        "entry_date": max(
            (str(row.get("entry_date", "")) for row in rows), default=None
        ),
        "scan_time": snapshot_time.isoformat() if snapshot_time is not None else None,
        "required_market_dates": sorted(
            {
                str(row.get("required_market_date"))
                for row in rows
                if str(row.get("required_market_date", "")).strip()
            }
        ),
        "strategies": available_strategies,
        "scan_scopes": available_scopes,
        "status": status,
        "source": "continuous_csv",
    }


def _scoped_shortlist_cache_key(
    *,
    db: MarketDatabase,
    scan_scope: str,
    tickers: list[str],
) -> str:
    """Build a stable cache key for a scoped shortlist request."""
    payload = {
        "scope": str(scan_scope or ""),
        "tickers": [str(ticker).upper() for ticker in tickers],
        "latest_market_date": _latest_market_date_for(db),
        "artifact_version": str(
            getattr(ShortlistEngine, "ARTIFACT_VERSION", "shortlist_v1")
        ),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _get_cached_scoped_shortlist(cache_key: str) -> pd.DataFrame | None:
    """Return a cached scoped shortlist copy when available."""
    with _SCOPED_SHORTLIST_CACHE_LOCK:
        cached = _SCOPED_SHORTLIST_CACHE.get(cache_key)
        if cached is None:
            return None
        _SCOPED_SHORTLIST_CACHE.move_to_end(cache_key)
        return cached.copy()


def _store_cached_scoped_shortlist(cache_key: str, df: pd.DataFrame) -> None:
    """Store a scoped shortlist in the in-process cache with simple LRU eviction."""
    cached_df = df.copy()
    with _SCOPED_SHORTLIST_CACHE_LOCK:
        _SCOPED_SHORTLIST_CACHE[cache_key] = cached_df
        _SCOPED_SHORTLIST_CACHE.move_to_end(cache_key)
        while len(_SCOPED_SHORTLIST_CACHE) > _SCOPED_SHORTLIST_CACHE_MAX_ENTRIES:
            _SCOPED_SHORTLIST_CACHE.popitem(last=False)


def _filter_shortlist_frame(
    df: pd.DataFrame,
    *,
    label: str | None = None,
    limit: int | None = None,
) -> pd.DataFrame:
    """Apply label and limit filters to a shortlist frame."""
    filtered = df.copy()
    if label:
        filtered = filtered[filtered["label"] == label].copy()
    if limit is not None:
        filtered = filtered.head(max(1, int(limit))).copy()
    return filtered.reset_index(drop=True)


def _normalize_playbook_risk_pct(value: object | None) -> float:
    """Clamp the playbook stop-distance control to a sane percent range."""
    try:
        risk_pct = float(value if value is not None else PLAYBOOK_DEFAULT_RISK_PCT)
    except (TypeError, ValueError):
        risk_pct = PLAYBOOK_DEFAULT_RISK_PCT
    return max(0.5, min(risk_pct, 25.0))


def _frame_series(frame: pd.DataFrame, *names: str) -> pd.Series:
    """Return the first matching column from a frame, or an empty series."""
    if frame is None or frame.empty:
        return pd.Series(dtype="float64")
    for name in names:
        if name in frame.columns:
            return frame[name]
    return pd.Series(dtype="float64")


def _frame_latest_value(frame: pd.DataFrame, *names: str) -> object | None:
    """Return the latest value for the first matching column name."""
    series = _frame_series(frame, *names)
    if series.empty:
        return None
    return series.iloc[-1]


def _playbook_stop_plan(frame: pd.DataFrame, risk_pct: float) -> dict[str, object]:
    """Build a simple stop plan from nearby technical support and a risk cap."""
    if frame is None or frame.empty:
        return {
            "entry": 0.0,
            "stop": 0.0,
            "stop_basis": "risk_cap",
            "support_level": None,
            "support_basis": None,
            "technical_risk_pct": None,
            "max_loss_pct": round(float(risk_pct), 2),
            "note": "No market history was available for stop planning.",
        }

    entry = _safe_float(_frame_latest_value(frame, "Close", "close"), 0.0) or 0.0
    if entry <= 0:
        return {
            "entry": 0.0,
            "stop": 0.0,
            "stop_basis": "risk_cap",
            "support_level": None,
            "support_basis": None,
            "technical_risk_pct": None,
            "max_loss_pct": round(float(risk_pct), 2),
            "note": "The latest close was unavailable, so the stop could not be priced.",
        }

    support_candidates: list[tuple[str, float]] = []

    def add_support(label: str, raw_value: object) -> None:
        value = _safe_float(raw_value)
        if value is None or value <= 0 or value >= entry:
            return
        support_candidates.append((label, float(value)))

    add_support("EMA 50", _frame_latest_value(frame, "EMA_50", "ema_50"))
    add_support(
        "Supertrend",
        _frame_latest_value(frame, "Supertrend", "supertrend"),
    )
    lows = pd.to_numeric(_frame_series(frame, "Low", "low"), errors="coerce").dropna()
    if not lows.empty:
        add_support("20D low", lows.tail(20).min())

    support_basis = None
    support_level = None
    technical_risk_pct = None
    if support_candidates:
        support_basis, support_level = max(
            support_candidates,
            key=lambda item: item[1],
        )
        technical_risk_pct = ((entry - support_level) / entry) * 100.0

    risk_stop = entry * (1.0 - (float(risk_pct) / 100.0))
    stop = risk_stop
    stop_basis = "risk_cap"
    note = (
        f"Using the {risk_pct:.1f}% risk cap because no nearby support was available."
    )

    if support_level is not None and support_level >= risk_stop:
        stop = support_level
        stop_basis = "technical"
        note = f"Nearest support ({support_basis}) sits inside your {risk_pct:.1f}% risk limit."
    elif support_level is not None:
        note = (
            f"{support_basis} support would risk {technical_risk_pct:.2f}%, "
            f"so the stop is capped at {risk_pct:.1f}%."
        )

    max_loss_pct = ((entry - stop) / entry) * 100.0 if entry else float(risk_pct)
    return {
        "entry": round(entry, 4),
        "stop": round(stop, 4),
        "stop_basis": stop_basis,
        "support_level": (
            round(float(support_level), 4) if support_level is not None else None
        ),
        "support_basis": support_basis,
        "technical_risk_pct": (
            round(float(technical_risk_pct), 2)
            if technical_risk_pct is not None
            else None
        ),
        "max_loss_pct": round(float(max_loss_pct), 2),
        "note": note,
    }


def _playbook_target_plan(
    frame: pd.DataFrame, stop_plan: dict[str, object]
) -> dict[str, object]:
    """Estimate a first upside target and its reward relative to the planned stop."""
    entry = _safe_float(stop_plan.get("entry"), 0.0) or 0.0
    stop = _safe_float(stop_plan.get("stop"), 0.0) or 0.0
    risk_per_unit = entry - stop
    if entry <= 0 or risk_per_unit <= 0:
        return {
            "target": None,
            "target_basis": None,
            "reward_pct": None,
            "reward_risk_ratio": None,
        }

    resistance_candidates = pd.to_numeric(
        _frame_series(frame, "High", "high"), errors="coerce"
    ).dropna()
    nearby_resistance = None
    if not resistance_candidates.empty:
        above_entry = resistance_candidates.tail(20)
        above_entry = above_entry[above_entry > entry * 1.005]
        if not above_entry.empty:
            nearby_resistance = float(above_entry.min())

    minimum_target = entry + (2.0 * risk_per_unit)
    if nearby_resistance is not None and nearby_resistance >= minimum_target:
        target = nearby_resistance
        target_basis = "20D resistance"
    else:
        target = minimum_target
        target_basis = "2R minimum"

    reward_pct = ((target - entry) / entry) * 100.0
    reward_risk_ratio = (target - entry) / risk_per_unit
    return {
        "target": round(float(target), 4),
        "target_basis": target_basis,
        "reward_pct": round(float(reward_pct), 2),
        "reward_risk_ratio": round(float(reward_risk_ratio), 2),
    }


def _playbook_candidate_metrics(frame: pd.DataFrame) -> dict[str, object]:
    """Summarize the rule inputs used by the hard-rule playbook screen."""
    if frame is None or frame.empty:
        return {
            "entry": None,
            "ema_50": None,
            "supertrend": None,
            "rsi": None,
            "pullback_pct": None,
            "avg_volume_20": None,
            "signal_age_days": None,
        }

    volume_series = pd.to_numeric(
        _frame_series(frame, "Volume", "volume"),
        errors="coerce",
    ).dropna()
    avg_volume_20 = (
        _safe_float(volume_series.tail(20).mean()) if not volume_series.empty else None
    )
    signal_series = _frame_series(frame, "Signal", "signal")
    signal_age = None
    if not signal_series.empty:
        signals = signal_series.fillna(0).astype(int)
        limit = min(len(signals), 31)
        for age in range(limit):
            idx = len(signals) - 1 - age
            if idx < 0:
                break
            if signals.iloc[idx] != 1:
                continue
            if idx + 1 < len(signals) and (signals.iloc[idx + 1 :] == -1).any():
                continue
            signal_age = age
            break
    return {
        "entry": _safe_float(_frame_latest_value(frame, "Close", "close")),
        "ema_50": _safe_float(_frame_latest_value(frame, "EMA_50", "ema_50")),
        "supertrend": _safe_float(
            _frame_latest_value(frame, "Supertrend", "supertrend")
        ),
        "rsi": _safe_float(_frame_latest_value(frame, "RSI", "rsi")),
        "pullback_pct": _safe_float(
            _frame_latest_value(frame, "Pullback_Pct", "pullback_pct")
        ),
        "avg_volume_20": avg_volume_20,
        "signal_age_days": signal_age,
    }


def _evaluate_playbook_rules(frame: pd.DataFrame) -> dict[str, object]:
    """Apply the dedicated evening swing hard rules for playbook trades."""
    metrics = _playbook_candidate_metrics(frame)
    entry = metrics["entry"]
    ema_50 = metrics["ema_50"]
    supertrend = metrics["supertrend"]
    rsi = metrics["rsi"]
    pullback_pct = metrics["pullback_pct"]
    avg_volume_20 = metrics["avg_volume_20"]
    signal_age_days = metrics["signal_age_days"]

    checks = [
        {
            "key": "above_ema_50",
            "label": "Above EMA 50",
            "passed": (
                entry is not None
                and ema_50 is not None
                and float(entry) > float(ema_50)
            ),
            "detail": (
                f"Close {entry:.2f} vs EMA 50 {ema_50:.2f}"
                if entry is not None and ema_50 is not None
                else "EMA 50 unavailable"
            ),
        },
        {
            "key": "above_supertrend",
            "label": "Above Supertrend",
            "passed": (
                entry is not None
                and supertrend is not None
                and float(entry) > float(supertrend)
            ),
            "detail": (
                f"Close {entry:.2f} vs Supertrend {supertrend:.2f}"
                if entry is not None and supertrend is not None
                else "Supertrend unavailable"
            ),
        },
        {
            "key": "healthy_rsi",
            "label": "RSI 45-65",
            "passed": (
                rsi is not None and PLAYBOOK_MIN_RSI <= float(rsi) <= PLAYBOOK_MAX_RSI
            ),
            "detail": (f"RSI {rsi:.2f}" if rsi is not None else "RSI unavailable"),
        },
        {
            "key": "recent_signal",
            "label": f"Signal <= {PLAYBOOK_MAX_SIGNAL_AGE_DAYS}d",
            "passed": (
                signal_age_days is not None
                and int(signal_age_days) <= PLAYBOOK_MAX_SIGNAL_AGE_DAYS
            ),
            "detail": (
                f"Signal age {int(signal_age_days)}d"
                if signal_age_days is not None
                else "No recent signal"
            ),
        },
        {
            "key": "liquidity_floor",
            "label": "20D avg vol >= 250k",
            "passed": (
                avg_volume_20 is not None
                and float(avg_volume_20) >= PLAYBOOK_MIN_AVG_VOLUME_20
            ),
            "detail": (
                f"20D avg vol {avg_volume_20:,.0f}"
                if avg_volume_20 is not None
                else "Volume unavailable"
            ),
        },
        {
            "key": "constructive_pullback",
            "label": "Pullback 2-8%",
            "passed": (
                pullback_pct is not None
                and PLAYBOOK_MIN_PULLBACK_PCT
                <= float(pullback_pct)
                <= PLAYBOOK_MAX_PULLBACK_PCT
            ),
            "detail": (
                f"Pullback {pullback_pct:.2f}%"
                if pullback_pct is not None
                else "Pullback unavailable"
            ),
        },
    ]
    passed_checks = [check for check in checks if bool(check["passed"])]
    failed_checks = [check for check in checks if not bool(check["passed"])]
    return {
        "passed": len(failed_checks) == 0,
        "checks": checks,
        "passed_checks": passed_checks,
        "failed_checks": failed_checks,
        "metrics": metrics,
    }


def _prefilter_playbook_tickers(
    db: MarketDatabase,
    tickers: list[str],
    latest_market_date: str | None,
) -> list[str] | None:
    """Use the persisted signal column to avoid loading the whole universe."""
    getter = getattr(db, "_get_connection", None)
    if not callable(getter) or not latest_market_date:
        return None
    try:
        cutoff = (
            pd.to_datetime(latest_market_date, errors="coerce")
            - pd.Timedelta(days=PLAYBOOK_MAX_SIGNAL_AGE_DAYS + 3)
        ).strftime("%Y-%m-%d")
        connection = getter()
        rows = connection.execute(
            "SELECT DISTINCT ticker FROM etf_data WHERE signal = 1 AND date >= ?",
            (cutoff,),
        ).fetchall()
        candidates = {str(row[0]).upper() for row in rows if row[0]}
        return [ticker for ticker in tickers if str(ticker).upper() in candidates]
    except Exception:
        logger.debug("Playbook signal prefilter unavailable", exc_info=True)
        return None


def _resolve_shortlist_universe(
    *,
    db: MarketDatabase,
    scan_scope: object | None = None,
    ticker_list: str | None = None,
    apply_nasdaq_vitality_filter: bool = True,
) -> list[str]:
    """Return the shortlist universe implied by the current scan source."""
    normalized_scope = _normalize_market_source(scan_scope)
    latest_market_date = _latest_market_date_for(db)
    base_tickers = list(_cached_backtest_universe(_db_path_for(db), latest_market_date))
    if normalized_scope == "nasdaq" and not apply_nasdaq_vitality_filter:
        nasdaq_catalogue = set(_load_metadata_file_map(NASDAQ_METADATA_PATH))
        base_tickers = [
            ticker for ticker in base_tickers if str(ticker).upper() in nasdaq_catalogue
        ]
    tickers = filter_tickers_by_exchange_and_list(
        base_tickers,
        ticker_list=ticker_list,
        scan_scope=normalized_scope,
    )
    if normalized_scope == "nasdaq" and apply_nasdaq_vitality_filter:
        tickers = filter_low_vitality_nasdaq_tickers(
            db_path=_db_path_for(db),
            latest_market_date=latest_market_date,
            tickers=tickers,
        )
    return [str(ticker).upper() for ticker in tickers if str(ticker).strip()]


# Database access function (FastAPI style)
def get_db():
    return MarketDatabase(db_path=get_paths()["data"]["etf_db"])


def get_query_service() -> MarketQueryService:
    return MarketQueryService(db=get_db())


def _latest_market_date_for(db) -> str | None:
    """Return the latest market date when the DB implementation exposes it."""
    getter = getattr(db, "get_latest_market_date", None)
    if callable(getter):
        try:
            return getter()
        except Exception:
            return None
    return None


def _db_path_for(db) -> str:
    """Return a usable database path for real and fake DB implementations."""
    db_path = getattr(db, "db_path", None)
    if db_path is not None:
        return str(db_path)
    return str(get_paths()["data"]["etf_db"])


def _is_stale_date(raw_date: object, threshold_days: int = 0) -> bool:
    if not raw_date:
        return True
    try:
        latest_day = pd.to_datetime(raw_date).date()
    except Exception:
        return True
    return (date.today() - latest_day).days > max(0, int(threshold_days))


SCREEN_RESULT_CACHE_VERSION = "screen_result_v7"


def _screen_cache_dir() -> Path:
    cache_root = Path(get_paths()["data"]["cache"])
    cache_dir = cache_root / "screen_requests"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _screen_request_signature(
    *,
    strategy_name: str,
    strategy_text: str,
    latest_market_date: str | None,
    scan_scope: str | None,
    exchange: str | None,
    ticker_list: str | None,
    tickers: list[str],
    fallback_mode: bool,
    disqualifiers: dict[str, bool] | None = None,
    database_mtime_ns: int = 0,
) -> str:
    universe_blob = "|".join(str(ticker).upper() for ticker in tickers)
    payload = {
        "cache_version": SCREEN_RESULT_CACHE_VERSION,
        "strategy_name": strategy_name,
        "strategy_text_sha": hashlib.sha256(strategy_text.encode("utf-8")).hexdigest(),
        "latest_market_date": latest_market_date or "",
        "database_mtime_ns": int(database_mtime_ns),
        "scan_scope": str(scan_scope or "").strip().lower(),
        "exchange": str(exchange or "").strip().lower(),
        "ticker_list_sha": hashlib.sha256(
            str(ticker_list or "").encode("utf-8")
        ).hexdigest(),
        "universe_sha": hashlib.sha256(universe_blob.encode("utf-8")).hexdigest(),
        "fallback_mode": bool(fallback_mode),
        "disqualifiers": dict(_normalize_screen_disqualifiers(**(disqualifiers or {}))),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


@lru_cache(maxsize=16)
def _load_cached_screen_result(cache_key: str, _cache_mtime_ns: int) -> dict | None:
    cache_path = _screen_cache_dir() / f"{cache_key}.pkl"
    if not cache_is_fresh(cache_path):
        return None
    try:
        cached = pd.read_pickle(cache_path)
    except Exception:
        return None
    return cached if isinstance(cached, dict) else None


def _save_cached_screen_result(cache_key: str, payload: dict) -> None:
    cache_path = _screen_cache_dir() / f"{cache_key}.pkl"
    try:
        pd.to_pickle(payload, cache_path)
        trim_cache()
    except Exception:
        try:
            if cache_path.exists():
                cache_path.unlink()
        except Exception:
            pass


def _normalize_screen_preset_name(value: object) -> str:
    """Return a stable preset label for the control-based screener."""
    name = str(value or "").strip()
    return name or SCREEN_PRESET_DEFAULT_NAME


def _normalize_screen_preset_entry(
    value: object,
    fallback_name: str | None = None,
) -> dict[str, object]:
    """Normalize one saved screener preset."""
    raw = value if isinstance(value, dict) else {}
    name = _normalize_screen_preset_name(raw.get("name") or fallback_name)
    dsl = str(raw.get("dsl") or raw.get("script") or "").strip()
    exit_dsl = str(raw.get("exit_dsl") or raw.get("exit") or "").strip()
    if dsl:
        result: dict[str, object] = {"name": name, "dsl": dsl}
        if exit_dsl:
            result["exit_dsl"] = exit_dsl
        return result
    filters = normalize_screen_filters(raw.get("filters", raw))
    return {
        "name": name,
        "filters": filters,
    }


def _normalize_screen_preset_payload(payload: object) -> dict[str, object]:
    """Normalize the full saved screener preset collection."""
    entries: list[dict[str, object]] = []
    updated_at = None
    active_name = SCREEN_PRESET_DEFAULT_NAME

    if isinstance(payload, dict):
        updated_at = payload.get("updated_at")
        active_name = _normalize_screen_preset_name(
            payload.get("active_name") or payload.get("name")
        )
        raw_presets = payload.get("presets")
        if isinstance(raw_presets, list):
            for raw_entry in raw_presets:
                entries.append(_normalize_screen_preset_entry(raw_entry))
        else:
            entries.append(
                _normalize_screen_preset_entry(payload, fallback_name=active_name)
            )

    deduped: list[dict[str, object]] = []
    seen_names: set[str] = set()
    for entry in entries:
        name = _normalize_screen_preset_name(entry.get("name"))
        if name in seen_names:
            continue
        seen_names.add(name)
        normalized_entry = {"name": name}
        dsl = str(entry.get("dsl") or "").strip()
        if dsl:
            normalized_entry["dsl"] = dsl
            exit_dsl = str(entry.get("exit_dsl") or "").strip()
            if exit_dsl:
                normalized_entry["exit_dsl"] = exit_dsl
        else:
            normalized_entry["filters"] = normalize_screen_filters(entry.get("filters"))
        deduped.append(normalized_entry)

    if not deduped:
        deduped.append(
            {
                "name": SCREEN_PRESET_DEFAULT_NAME,
                "filters": normalize_screen_filters(DEFAULT_SCREEN_FILTERS),
            }
        )

    active = next(
        (entry for entry in deduped if entry["name"] == active_name),
        deduped[0],
    )
    return {
        "schema_version": SCREEN_PRESET_SCHEMA_VERSION,
        "updated_at": updated_at,
        "active_name": active["name"],
        "default_filters": normalize_screen_filters(DEFAULT_SCREEN_FILTERS),
        "presets": deduped,
    }


def _load_screen_preset_payload() -> dict[str, object]:
    """Load the saved screener presets from config."""
    if not SCREEN_PRESET_CONFIG_PATH.exists():
        return _normalize_screen_preset_payload({})
    try:
        with open(SCREEN_PRESET_CONFIG_PATH, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception as exc:
        logger.warning("Failed to read screener preset JSON: %s", exc, exc_info=True)
        fallback = _normalize_screen_preset_payload({})
        fallback["error"] = "could_not_read"
        return fallback
    return _normalize_screen_preset_payload(payload)


def _save_screen_preset_payload(payload: object) -> dict[str, object]:
    """Persist the saved screener preset collection to config."""
    normalized = _normalize_screen_preset_payload(payload)
    SCREEN_PRESET_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    saved_payload = {
        "schema_version": SCREEN_PRESET_SCHEMA_VERSION,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "active_name": normalized["active_name"],
        "presets": normalized["presets"],
    }
    with open(SCREEN_PRESET_CONFIG_PATH, "w", encoding="utf-8") as handle:
        json.dump(saved_payload, handle, indent=2, sort_keys=True)
    return _normalize_screen_preset_payload(saved_payload)


def _normalize_custom_ticker_list_value(value: object) -> list[str]:
    """Return a stable, uppercase, de-duplicated ticker list from raw JSON input."""
    if isinstance(value, dict):
        value = value.get("tickers", [])

    if value is None:
        raw_items: list[object] = []
    elif isinstance(value, str):
        raw_items = re.split(r"[\s,;]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = []

    tickers: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        ticker = str(item or "").strip().upper()
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        tickers.append(ticker)
    return tickers


def _normalize_custom_ticker_list_name(value: object) -> str:
    """Return a stable display name for the saved custom list."""
    name = str(value or "").strip()
    return name or CUSTOM_TICKER_LIST_DEFAULT_NAME


def _normalize_custom_ticker_list_entry(
    value: object,
    fallback_name: str | None = None,
) -> dict[str, object] | None:
    """Normalize a single named ticker list entry."""
    name = _normalize_custom_ticker_list_name(fallback_name)
    tickers_source: object = []
    if isinstance(value, dict):
        name = _normalize_custom_ticker_list_name(
            value.get("name")
            or value.get("list_name")
            or value.get("label")
            or fallback_name
        )
        tickers_source = value.get("tickers", [])
    else:
        tickers_source = value

    tickers = _normalize_custom_ticker_list_value(tickers_source)
    if not tickers and not name:
        return None
    return {
        "name": name,
        "tickers": tickers,
        "count": len(tickers),
    }


def _normalize_custom_ticker_lists_payload(payload: object) -> dict:
    """Normalize the stored custom-list collection to a consistent structure."""
    entries: list[dict[str, object]] = []
    active_name = CUSTOM_TICKER_LIST_DEFAULT_NAME
    updated_at = None

    if isinstance(payload, dict):
        updated_at = payload.get("updated_at")
        active_list_name = None
        active_list_value = payload.get("active_list")
        if isinstance(active_list_value, dict):
            active_list_name = active_list_value.get("name")
        active_name = _normalize_custom_ticker_list_name(
            payload.get("active_name") or active_list_name or payload.get("name")
        )
        raw_lists = payload.get("lists")
        if isinstance(raw_lists, list):
            for raw_entry in raw_lists:
                entry = _normalize_custom_ticker_list_entry(raw_entry)
                if entry and entry["name"] not in {item["name"] for item in entries}:
                    entries.append(entry)
        else:
            entry = _normalize_custom_ticker_list_entry(
                payload,
                fallback_name=active_name,
            )
            if entry:
                entries.append(entry)
    elif isinstance(payload, (list, tuple, set, str)):
        entry = _normalize_custom_ticker_list_entry(payload, fallback_name=active_name)
        if entry:
            entries.append(entry)

    if not entries:
        entries.append(
            {
                "name": CUSTOM_TICKER_LIST_DEFAULT_NAME,
                "tickers": [],
                "count": 0,
            }
        )

    deduped: list[dict[str, object]] = []
    seen_names: set[str] = set()
    for entry in entries:
        name = _normalize_custom_ticker_list_name(entry.get("name"))
        if name in seen_names:
            continue
        seen_names.add(name)
        deduped.append(
            {
                "name": name,
                "tickers": _normalize_custom_ticker_list_value(
                    entry.get("tickers", [])
                ),
                "count": len(
                    _normalize_custom_ticker_list_value(entry.get("tickers", []))
                ),
            }
        )

    active = next(
        (entry for entry in deduped if entry["name"] == active_name), deduped[0]
    )
    total_unique: list[str] = []
    seen_tickers: set[str] = set()
    for entry in deduped:
        for ticker in entry["tickers"]:
            if ticker in seen_tickers:
                continue
            seen_tickers.add(ticker)
            total_unique.append(ticker)

    return {
        "schema_version": CUSTOM_TICKER_LIST_SCHEMA_VERSION,
        "updated_at": updated_at,
        "active_name": active["name"],
        "name": active["name"],
        "tickers": list(active["tickers"]),
        "count": len(active["tickers"]),
        "active_list": dict(active),
        "lists": deduped,
        "list_count": len(deduped),
        "total_count": len(total_unique),
    }


def _load_custom_ticker_list_payload() -> dict:
    """Load the persisted custom ticker list JSON from config."""
    if not CUSTOM_TICKER_LIST_CONFIG_PATH.exists():
        return _normalize_custom_ticker_lists_payload({})

    try:
        with open(CUSTOM_TICKER_LIST_CONFIG_PATH, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception as exc:
        logger.warning("Failed to read custom ticker list JSON: %s", exc, exc_info=True)
        fallback = _normalize_custom_ticker_lists_payload({})
        fallback["error"] = "could_not_read"
        return fallback

    return _normalize_custom_ticker_lists_payload(payload)


def _save_custom_ticker_list_payload(payload: object) -> dict:
    """Persist the custom ticker list JSON to config."""
    normalized_collection = _normalize_custom_ticker_lists_payload(payload)
    CUSTOM_TICKER_LIST_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    saved_payload = {
        "schema_version": CUSTOM_TICKER_LIST_SCHEMA_VERSION,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "active_name": normalized_collection["active_name"],
        "name": normalized_collection["active_name"],
        "count": normalized_collection["count"],
        "tickers": normalized_collection["tickers"],
        "active_list": normalized_collection["active_list"],
        "lists": normalized_collection["lists"],
        "list_count": normalized_collection["list_count"],
        "total_count": normalized_collection["total_count"],
    }
    CUSTOM_TICKER_LIST_CONFIG_PATH.write_text(
        json.dumps(saved_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return saved_payload


@app.get("/api/job-progress")
async def job_progress():
    """Return the latest dashboard job progress snapshot."""
    with _JOB_PROGRESS_LOCK:
        return _json_safe_value(dict(_JOB_PROGRESS_STATE))


@app.post("/api/jobs/{job}/cancel")
async def cancel_dashboard_job(job: str, request: Request):
    """Request cooperative cancellation of a running dashboard job."""
    if job not in {"screen", "market-refresh"}:
        raise HTTPException(status_code=404, detail="Unknown cancellable job")
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    request_id = str(payload.get("request_id") or "").strip() or None
    cancelled = _request_job_cancellation(job, request_id)
    if cancelled:
        with _JOB_PROGRESS_LOCK:
            progress_pct = _finite_number(_JOB_PROGRESS_STATE.get("pct"), 0.0)
            progress_label = str(
                _JOB_PROGRESS_STATE.get("label") or job.replace("-", " ").title()
            )
        _set_job_progress(
            job,
            "cancelling",
            pct=progress_pct,
            label=progress_label,
            detail="Stopping at the next safe checkpoint...",
            active=True,
        )
    return {"job": job, "request_id": request_id, "cancel_requested": cancelled}


@app.get("/api/screen/events")
async def screen_events(
    run_id: str,
    after_seq: int = 0,
    limit: int = 200,
):
    """Return incremental progress and match events for a screen run."""
    return _json_safe_value(_get_screen_events(run_id, after_seq, limit))


@app.get("/api/backtest/events")
async def backtest_events(
    run_id: Optional[str] = None,
    after_seq: int = 0,
    limit: int = 200,
):
    """Return sequenced race events for a backtest run."""
    return _json_safe_value(
        _get_backtest_race_events(run_id, after_seq=after_seq, limit=limit)
    )


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """Suppress noisy favicon 404s until a real icon is added."""
    return Response(status_code=204)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Main dashboard page."""
    db = get_db()
    try:
        latest_market_date = _latest_market_date_for(db)
        tickers = list(_cached_dashboard_tickers(_db_path_for(db), latest_market_date))
    except Exception:
        tickers = []

    strategies = get_strategies()
    custom_ticker_lists = _load_custom_ticker_list_payload()
    browser_log_relay_version = "dev"
    try:
        browser_log_relay_version = str(
            int(
                (Path(__file__).parent / "static" / "js" / "browser-log-relay.js")
                .stat()
                .st_mtime_ns
            )
        )
    except Exception:
        pass
    response = templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "tickers": tickers,
            "strategies": strategies,
            "custom_ticker_lists": custom_ticker_lists,
            "dashboard_scripts": dashboard_script_urls(),
            "browser_log_relay_version": browser_log_relay_version,
        },
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/api/strategies")
async def list_strategies():
    """Get list of available strategies."""
    return get_strategies()


@app.get("/api/dslx-strategies")
async def list_dslx_strategies():
    """List the file-backed DSLX scripts available to the editor."""
    return get_dslx_strategies()


@app.get("/api/dslx-strategy/{name}")
async def get_dslx_strategy(name: str):
    """Load one canonical DSLX script for the browser editor."""
    path = _dslx_strategy_path(name)
    if not path.exists():
        raise HTTPException(status_code=404, detail="DSLX strategy not found")
    content = path.read_text(encoding="utf-8")
    try:
        parse_program(content)
    except DSLXError as exc:
        logger.warning(
            "DSLX strategy load validation failed for %s: %s", path.name, exc
        )
        raise HTTPException(
            status_code=422, detail=f"Invalid DSLX strategy: {exc}"
        ) from exc
    return {"name": path.stem, "content": content}


@app.post("/api/dslx-strategy/save")
async def save_dslx_strategy(request: Request):
    """Validate and save a canonical DSLX strategy file."""
    data = await request.json()
    name = str(data.get("name") or "").removesuffix(".dslx")
    content = str(data.get("content") or "")
    if not content.strip():
        raise HTTPException(status_code=400, detail="DSLX content is required")
    path = _dslx_strategy_path(name)
    try:
        parse_program(content)
    except DSLXError as exc:
        logger.warning(
            "DSLX strategy save validation failed for %s: %s", path.name, exc
        )
        raise HTTPException(
            status_code=422, detail=f"Invalid DSLX strategy: {exc}"
        ) from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.rstrip() + "\n", encoding="utf-8")
    return {"status": "success", "name": path.stem, "message": f"Saved {path.name}"}


@app.get("/api/strategy/{name}")
async def get_strategy(name: str):
    """Get strategy content."""
    content = load_strategy_content(name)
    if not content:
        raise HTTPException(status_code=404, detail="Strategy not found")
    return {"name": name, "content": content}


@app.get("/api/ticker-universe")
async def ticker_universe():
    """Return the cached ticker universe with names for the list builder."""
    db = get_db()
    try:
        latest_market_date = _latest_market_date_for(db)
        items = list(_cached_dashboard_universe(_db_path_for(db), latest_market_date))
    except Exception as exc:
        logger.warning(
            "Ticker universe endpoint fell back to empty payload: %s",
            exc,
            exc_info=True,
        )
        items = []

    return {
        "count": len(items),
        "items": items,
        "latest_market_date": _latest_market_date_for(db),
    }


@app.get("/api/query/catalog")
async def query_catalog():
    """Describe the supported structured dashboard and CLI query surfaces."""
    db = get_db()
    service = MarketQueryService(db=db)
    catalog = service.query_catalog()
    try:
        catalog["tickers"] = list(
            _cached_dashboard_tickers(
                _db_path_for(db),
                _latest_market_date_for(db),
            )
        )
    except Exception:
        catalog["tickers"] = []
    return _json_safe_value(catalog)


@app.get("/api/query/run")
async def query_run(
    dataset: str,
    ticker: Optional[str] = None,
    source: Optional[str] = None,
    ticker_list: Optional[str] = None,
    signal: Optional[str] = None,
    min_reliability: Optional[float] = None,
    signal_age_max: Optional[int] = None,
    refresh_if_needed: bool = False,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    days: Optional[int] = None,
    columns: Optional[str] = None,
    limit: Optional[int] = None,
    label: Optional[str] = None,
    sort_by: Optional[str] = None,
):
    """Execute a structured query over Parquet history or cached artifacts."""
    service = get_query_service()
    try:
        refresh_meta: dict[str, object] | None = None
        if str(dataset or "").strip().lower() == "signal_scan" and refresh_if_needed:
            metadata_path, collection_mode = _market_source_config(source)
            tracked_tickers_override = None
            if (
                _normalize_market_source(source) == "list"
                and str(ticker_list or "").strip()
            ):
                tracked_tickers_override = _parse_strategy_selection(ticker_list)
            refresher = MarketDataRefresher(
                db_path=str(get_db().db_path),
                etfs_file=str(metadata_path),
                collection_mode=collection_mode,
                tracked_tickers_override=tracked_tickers_override,
            )
            status = refresher.get_status(stale_after_days=0)
            refresh_meta = {
                "requested": False,
                "status_before": _json_safe_value(status),
                "result": None,
            }
            if bool(status.get("is_stale")):
                refresh_result = _refresh_market_data_for_gui(
                    source=source,
                    ticker_list=ticker_list,
                    rebuild_shortlist=False,
                )
                refresh_meta["requested"] = True
                refresh_meta["result"] = _json_safe_value(refresh_result)
        result = service.run_query(
            dataset,
            ticker=ticker,
            source=source,
            signal=signal,
            min_reliability=min_reliability,
            signal_age_max=signal_age_max,
            start_date=start_date,
            end_date=end_date,
            days=days,
            columns=columns,
            limit=limit,
            label=label,
            sort_by=sort_by,
        )
        if refresh_meta is not None:
            result["refresh"] = refresh_meta
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Structured query endpoint failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Query failed") from exc
    return _json_safe_value(result)


@app.get("/api/custom-ticker-list")
async def get_custom_ticker_list():
    """Return the persisted custom ticker list for the list builder."""
    return _load_custom_ticker_list_payload()


@app.post("/api/custom-ticker-list")
async def save_custom_ticker_list(request: Request):
    """Persist a user-built ticker list to config/custom_ticker_list.json."""
    try:
        payload = await request.json()
    except Exception as exc:
        logger.warning("Invalid custom ticker list JSON: %s", exc, exc_info=True)
        raise HTTPException(status_code=400, detail="invalid json")

    try:
        saved = _save_custom_ticker_list_payload(payload)
    except Exception as exc:
        logger.error("Custom ticker list save failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))

    return {
        "status": "success",
        "schema_version": saved["schema_version"],
        "active_name": saved["active_name"],
        "name": saved["name"],
        "count": saved["count"],
        "updated_at": saved["updated_at"],
        "tickers": saved["tickers"],
        "lists": saved["lists"],
        "list_count": saved["list_count"],
        "total_count": saved["total_count"],
        "path": str(CUSTOM_TICKER_LIST_CONFIG_PATH).replace("\\", "/"),
    }


@app.get("/api/screen/presets")
async def get_screen_presets():
    """Return the saved control-based screener presets."""
    return _load_screen_preset_payload()


@app.post("/api/screen/presets")
async def save_screen_presets(request: Request):
    """Persist control-based screener presets to config/screener_presets.json."""
    try:
        payload = await request.json()
    except Exception as exc:
        logger.warning("Invalid screener preset JSON: %s", exc, exc_info=True)
        raise HTTPException(status_code=400, detail="invalid json")

    try:
        saved = _save_screen_preset_payload(payload)
    except Exception as exc:
        logger.error("Screener preset save failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))

    return saved


@app.get("/api/market-status")
def market_status(
    stale_after_days: int = 0,
    source: Optional[str] = None,
    ticker_list: Optional[str] = None,
):
    """Return freshness information about the underlying market data cache."""
    metadata_path, collection_mode = _market_source_config(source)
    tracked_tickers_override = None
    if _normalize_market_source(source) == "list" and str(ticker_list or "").strip():
        tracked_tickers_override = _parse_strategy_selection(ticker_list)
    refresher = MarketDataRefresher(
        db_path=str(get_db().db_path),
        etfs_file=str(metadata_path),
        collection_mode=collection_mode,
        tracked_tickers_override=tracked_tickers_override,
    )
    try:
        return refresher.get_status(stale_after_days=stale_after_days)
    except Exception as e:
        logger.error("Market status endpoint failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/continuous-matches")
def continuous_matches(
    strategy: Optional[str] = None,
    scan_scope: Optional[str] = None,
):
    """Serve the runner's precomputed snapshot without refreshing or screening."""
    try:
        return _json_safe_value(
            _continuous_snapshot_payload(strategy=strategy, scan_scope=scan_scope)
        )
    except (ContinuousRunnerConfigError, OSError, ValueError) as exc:
        logger.warning("Continuous match snapshot unavailable: %s", exc)
        return JSONResponse(
            status_code=503,
            content={
                "state": "malformed",
                "is_stale": True,
                "matches": [],
                "total_candidates": 0,
                "detail": str(exc),
            },
        )


@app.post("/api/market-data/refresh")
def refresh_market_data(
    force: bool = True,
    stale_after_days: int = 0,
    depth: int = 180,
    max_workers: int = 2,
    source: Optional[str] = None,
    ticker_list: Optional[str] = None,
    request_id: Optional[str] = None,
    missing_only: bool = False,
    history_years: int = 0,
):
    """Refresh stale market data, then rebuild shortlist artifacts."""
    if history_years not in (0, 1, 3, 5, 10):
        raise HTTPException(
            status_code=422, detail="Choose 1, 3, 5 or 10 years, or 0 for latest prices"
        )
    if history_years and missing_only:
        raise HTTPException(
            status_code=422, detail="History download cannot use missing_only"
        )
    safe_depth = max(60, min(int(depth), 1500))
    safe_workers = max(1, min(int(max_workers), 16))
    safe_stale_after_days = max(0, min(int(stale_after_days), 30))
    metadata_path, collection_mode = _market_source_config(source)
    tracked_tickers_override = None
    if _normalize_market_source(source) == "list" and str(ticker_list or "").strip():
        tracked_tickers_override = _parse_strategy_selection(ticker_list)
    logger.info(
        "Dashboard market refresh requested: source=%s force=%s stale_after_days=%s depth=%s max_workers=%s ticker_count=%s missing_only=%s",
        source or "default",
        force,
        safe_stale_after_days,
        safe_depth,
        safe_workers,
        len(tracked_tickers_override or []),
        missing_only,
    )
    refresh_request_id, cancel_event = _begin_cancellable_job(
        "market-refresh", request_id
    )
    refresher = MarketDataRefresher(
        db_path=str(get_db().db_path),
        etfs_file=str(metadata_path),
        collection_mode=collection_mode,
        tracked_tickers_override=tracked_tickers_override,
    )
    try:
        refresh_kwargs = {
            "depth": safe_depth,
            "stale_after_days": safe_stale_after_days,
            "force": force,
            "max_workers": safe_workers,
            "rebuild_shortlist": not missing_only,
        }
        if history_years:
            refresh_kwargs["history_years"] = history_years
        if (
            "missing_only"
            in inspect.signature(refresher.refresh_market_data).parameters
        ):
            refresh_kwargs["missing_only"] = missing_only
        if (
            not missing_only
            and "progress_callback"
            in inspect.signature(refresher.refresh_market_data).parameters
        ):
            refresh_kwargs["progress_callback"] = _update_job_progress
        if (
            "cancel_event"
            in inspect.signature(refresher.refresh_market_data).parameters
        ):
            refresh_kwargs["cancel_event"] = cancel_event
        if not missing_only:
            _set_job_progress(
                "market-refresh",
                "starting",
                pct=2.0,
                label="Market Refresh",
                detail="Preparing market refresh",
                active=True,
            )
        result = refresher.refresh_market_data(**refresh_kwargs)
        if result.get("cancelled"):
            return JSONResponse(status_code=409, content=_json_safe_value(result))
        logger.info(
            "Dashboard market refresh finished: requested=%s refreshed=%s failed=%s shortlist_rebuilt=%s latest_market_date=%s",
            result.get("requested"),
            result.get("refreshed"),
            result.get("failed"),
            result.get("shortlist_rebuilt"),
            result.get("latest_market_date"),
        )
        return result
    except Exception as e:
        if not missing_only:
            _set_job_progress(
                "market-refresh",
                "failed",
                pct=100.0,
                label="Market Refresh",
                detail=str(e),
                active=False,
                error=str(e),
            )
        logger.error("Market refresh endpoint failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if not missing_only:
            _clear_job_progress("market-refresh")
        _finish_cancellable_job("market-refresh", refresh_request_id)


def _refresh_market_data_for_gui(
    source: Optional[str] = None,
    ticker_list: Optional[str] = None,
    *,
    rebuild_shortlist: bool = True,
    cancel_event: Event | None = None,
) -> dict[str, object] | None:
    """Top up market data for GUI-driven actions when a user asks for it."""
    if _normalize_market_source(source) == "all":
        results = []
        for child_source in ("xetra", "nasdaq", "sweden", "norway", "denmark"):
            result = _refresh_market_data_for_gui(
                source=child_source,
                ticker_list=ticker_list,
                rebuild_shortlist=False,
                cancel_event=cancel_event,
            )
            if result:
                results.append(result)
        return {
            "requested": sum(int(item.get("requested", 0)) for item in results),
            "refreshed": sum(int(item.get("refreshed", 0)) for item in results),
            "failed": sum(int(item.get("failed", 0)) for item in results),
            "shortlist_rebuilt": False,
        }
    metadata_path, collection_mode = _market_source_config(source)
    tracked_tickers_override = None
    if _normalize_market_source(source) == "list" and str(ticker_list or "").strip():
        tracked_tickers_override = _parse_strategy_selection(ticker_list)
    logger.info(
        "Dashboard GUI refresh starting: source=%s metadata=%s collection_mode=%s ticker_count=%s",
        source or "default",
        metadata_path,
        collection_mode,
        len(tracked_tickers_override or []),
    )
    refresher = MarketDataRefresher(
        db_path=str(get_db().db_path),
        etfs_file=str(metadata_path),
        collection_mode=collection_mode,
        tracked_tickers_override=tracked_tickers_override,
    )
    try:
        refresh_kwargs = {
            "depth": 180,
            "stale_after_days": 0,
            "force": False,
            "max_workers": 2,
            "rebuild_shortlist": rebuild_shortlist,
        }
        if (
            "progress_callback"
            in inspect.signature(refresher.refresh_market_data).parameters
        ):
            refresh_kwargs["progress_callback"] = _update_job_progress
        if (
            cancel_event is not None
            and "cancel_event"
            in inspect.signature(refresher.refresh_market_data).parameters
        ):
            refresh_kwargs["cancel_event"] = cancel_event
        _set_job_progress(
            "market-refresh",
            "starting",
            pct=2.0,
            label="Market Refresh",
            detail="Preparing market refresh",
            active=True,
        )
        result = refresher.refresh_market_data(**refresh_kwargs)
        logger.info(
            "Dashboard GUI refresh finished: requested=%s refreshed=%s failed=%s shortlist_rebuilt=%s",
            result.get("requested"),
            result.get("refreshed"),
            result.get("failed"),
            result.get("shortlist_rebuilt"),
        )
        return result
    except Exception as e:
        logger.warning("GUI market refresh failed: %s", e, exc_info=True)
        return None
    finally:
        _clear_job_progress("market-refresh")


@app.get("/api/shortlist")
async def shortlist(
    limit: int = 50,
    label: Optional[str] = None,
    refresh: bool = False,
    scan_scope: Optional[str] = None,
    ticker_list: Optional[str] = None,
):
    """Return the cached shortlist, rebuilding it only when needed."""
    safe_limit = max(1, min(int(limit), 250))
    safe_label = label.title() if label else None
    if safe_label not in {None, "Buy", "Watch", "Skip"}:
        raise HTTPException(status_code=400, detail="label must be Buy, Watch, or Skip")

    db = get_db()
    normalized_scope = _normalize_market_source(scan_scope)
    scoped_tickers = _resolve_shortlist_universe(
        db=db,
        scan_scope=normalized_scope,
        ticker_list=ticker_list,
    )
    is_scoped_shortlist = normalized_scope in {"list", "sweden", "nasdaq", "norway", "denmark"} or bool(
        str(ticker_list or "").strip()
    )
    engine = ShortlistEngine(
        db_path=str(db.db_path),
        metadata_path=str(_market_source_config(normalized_scope)[0]),
        metadata_map_override=(
            _cached_etf_metadata_map() if is_scoped_shortlist else None
        ),
    )
    try:
        if is_scoped_shortlist:
            if not scoped_tickers:
                df = pd.DataFrame()
            else:
                cache_key = _scoped_shortlist_cache_key(
                    db=db,
                    scan_scope=normalized_scope,
                    tickers=scoped_tickers,
                )
                cached_df = None if refresh else _get_cached_scoped_shortlist(cache_key)
                if cached_df is None:
                    cached_df = engine.get_shortlist(
                        limit=None,
                        label=None,
                        refresh=refresh,
                        tickers=scoped_tickers,
                        persist=False,
                    )
                    _store_cached_scoped_shortlist(cache_key, cached_df)
                df = _filter_shortlist_frame(
                    cached_df,
                    label=safe_label,
                    limit=safe_limit,
                )
        else:
            df = engine.get_shortlist(
                limit=safe_limit, label=safe_label, refresh=refresh
            )
    except Exception as e:
        logger.error("Shortlist endpoint failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

    rows = []
    for _, row in df.iterrows():
        reasons_raw = row.get("reasons_json", "[]")
        components_raw = row.get("components_json", "{}")
        try:
            reasons = json.loads(reasons_raw) if reasons_raw else []
        except Exception:
            reasons = []
        try:
            components = json.loads(components_raw) if components_raw else {}
        except Exception:
            components = {}

        rows.append(
            {
                "ticker": row["ticker"],
                "name": row.get("name", row["ticker"]),
                "label": row.get("label", "Watch"),
                "issuer": row.get("issuer", ""),
                "asset_class": row.get("asset_class", ""),
                "region": row.get("region", ""),
                "close": round(float(row.get("close", 0.0) or 0.0), 4),
                "volume": int(row.get("volume", 0) or 0),
                "recent_entry_days": (
                    int(row["recent_entry_days"])
                    if pd.notna(row.get("recent_entry_days"))
                    else None
                ),
                "product_score": round(float(row.get("product_score", 0.0) or 0.0), 2),
                "exposure_score": round(
                    float(row.get("exposure_score", 0.0) or 0.0), 2
                ),
                "technical_score": round(
                    float(row.get("technical_score", 0.0) or 0.0), 2
                ),
                "final_score": round(float(row.get("final_score", 0.0) or 0.0), 2),
                "reasons": reasons,
                "components": components,
                "as_of_date": row.get("as_of_date"),
                "updated_at": row.get("updated_at"),
            }
        )

    label_counts = {
        grade: sum(1 for item in rows if item["label"] == grade)
        for grade in ["Buy", "Watch", "Skip"]
    }

    return {
        "as_of_date": rows[0]["as_of_date"] if rows else None,
        "count": len(rows),
        "labels": label_counts,
        "scan_scope": normalized_scope,
        "source_count": len(scoped_tickers) if is_scoped_shortlist else None,
        "rows": rows,
    }


@app.get("/api/playbook")
async def playbook(
    limit: int = 12,
    risk_pct: float = PLAYBOOK_DEFAULT_RISK_PCT,
    refresh: bool = False,
    scan_scope: Optional[str] = None,
    ticker_list: Optional[str] = None,
):
    """Return an actionable nightly trade list with simple stop planning."""
    safe_limit = max(1, min(int(limit), 25))
    safe_risk_pct = _normalize_playbook_risk_pct(risk_pct)

    db = get_db()
    latest_market_date = _latest_market_date_for(db)
    latest_market_ts = (
        pd.to_datetime(latest_market_date, errors="coerce")
        if latest_market_date
        else pd.NaT
    )
    normalized_scope = _normalize_market_source(scan_scope)
    scoped_tickers = _resolve_shortlist_universe(
        db=db,
        scan_scope=normalized_scope,
        ticker_list=ticker_list,
    )
    is_scoped_playbook = normalized_scope in {"list", "sweden", "nasdaq", "norway", "denmark"} or bool(
        str(ticker_list or "").strip()
    )
    engine = ShortlistEngine(
        db_path=str(db.db_path),
        metadata_path=str(_market_source_config(normalized_scope)[0]),
        metadata_map_override=(
            _cached_etf_metadata_map() if is_scoped_playbook else None
        ),
    )
    try:
        playbook_universe = (
            [str(ticker).upper() for ticker in scoped_tickers]
            if is_scoped_playbook
            else [str(ticker).upper() for ticker in db.get_tickers()]
        )
    except Exception as exc:
        logger.error("Playbook universe build failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))

    prefiltered_tickers = _prefilter_playbook_tickers(
        db, playbook_universe, latest_market_date
    )
    if prefiltered_tickers is not None:
        playbook_universe = prefiltered_tickers

    if not playbook_universe:
        return {
            "as_of_date": None,
            "count": 0,
            "risk_pct": safe_risk_pct,
            "scan_scope": normalized_scope,
            "source_count": len(scoped_tickers) if is_scoped_playbook else None,
            "summary": {
                "trade_count": 0,
                "watch_count": 0,
                "risk_capped_count": 0,
                "stale_excluded_count": 0,
            },
            "rows": [],
        }

    rows: list[dict[str, object]] = []
    stale_excluded_count = 0

    def load_candidate(ticker: str) -> tuple[str, pd.DataFrame]:
        return ticker, engine._load_frame(ticker)

    worker_count = min(12, max(4, os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        candidate_futures = {
            executor.submit(load_candidate, ticker): ticker
            for ticker in playbook_universe
        }
        for future in as_completed(candidate_futures):
            ticker, normalized_frame = future.result()
            if normalized_frame.empty or len(normalized_frame) < 60:
                continue
            candidate_as_of_date = None
            if "Date" in normalized_frame.columns:
                candidate_as_of_date = pd.to_datetime(
                    normalized_frame["Date"].iloc[-1], errors="coerce"
                ).strftime("%Y-%m-%d")
            candidate_ts = (
                pd.to_datetime(candidate_as_of_date, errors="coerce")
                if candidate_as_of_date
                else pd.NaT
            )
            if (
                pd.notna(latest_market_ts)
                and pd.notna(candidate_ts)
                and (latest_market_ts.normalize() - candidate_ts.normalize()).days > 3
            ):
                stale_excluded_count += 1
                continue
            rule_eval = _evaluate_playbook_rules(normalized_frame)
            rule_score = len(rule_eval["passed_checks"])
            if rule_score < PLAYBOOK_MIN_WATCH_RULES:
                continue
            stop_plan = _playbook_stop_plan(normalized_frame, safe_risk_pct)
            target_plan = _playbook_target_plan(normalized_frame, stop_plan)
            is_trade = bool(rule_eval["passed"])
            decision = "Trade" if is_trade else "Watch"
            if is_trade and stop_plan["stop_basis"] == "risk_cap":
                decision = "Trade With Tight Cap"
            meta = engine._build_metadata(ticker)
            metrics = rule_eval["metrics"]
            passed_rules = [
                f"{check['label']}: {check['detail']}"
                for check in rule_eval["passed_checks"]
            ]
            failed_rules = [
                f"Missing {check['label']}" for check in rule_eval["failed_checks"]
            ]
            matched_rules = (passed_rules + failed_rules)[:6]

            rows.append(
                {
                    "ticker": ticker,
                    "name": meta.get("name", ticker),
                    "label": "Buy" if is_trade else "Watch",
                    "decision": decision,
                    "entry": stop_plan["entry"],
                    "stop": stop_plan["stop"],
                    "target": target_plan["target"],
                    "target_basis": target_plan["target_basis"],
                    "reward_pct": target_plan["reward_pct"],
                    "reward_risk_ratio": target_plan["reward_risk_ratio"],
                    "max_loss_pct": stop_plan["max_loss_pct"],
                    "stop_basis": stop_plan["stop_basis"],
                    "support_level": stop_plan["support_level"],
                    "support_basis": stop_plan["support_basis"],
                    "technical_risk_pct": stop_plan["technical_risk_pct"],
                    "note": stop_plan["note"],
                    "final_score": float(rule_score),
                    "recent_entry_days": (
                        int(metrics["signal_age_days"])
                        if metrics["signal_age_days"] is not None
                        else None
                    ),
                    "close": round(float(metrics["entry"] or 0.0), 4),
                    "volume": int(metrics["avg_volume_20"] or 0),
                    "reasons": matched_rules,
                    "data_source": "playbook_rules",
                    "rsi": (
                        round(float(metrics["rsi"]), 2)
                        if metrics["rsi"] is not None
                        else None
                    ),
                    "pullback_pct": (
                        round(float(metrics["pullback_pct"]), 2)
                        if metrics["pullback_pct"] is not None
                        else None
                    ),
                    "as_of_date": candidate_as_of_date,
                }
            )
    rows = sorted(
        rows,
        key=lambda item: (
            0 if str(item["decision"]).startswith("Trade") else 1,
            (
                int(item["recent_entry_days"])
                if item["recent_entry_days"] is not None
                else 999
            ),
            -float(item["final_score"] or 0.0),
            -float(item["reward_risk_ratio"] or 0.0),
            -float(item["volume"] or 0),
            str(item["ticker"] or ""),
        ),
    )[:safe_limit]

    trade_count = sum(1 for item in rows if str(item["decision"]).startswith("Trade"))
    watch_count = sum(1 for item in rows if str(item["decision"]) == "Watch")
    risk_capped_count = sum(1 for item in rows if str(item["stop_basis"]) == "risk_cap")
    return {
        "as_of_date": latest_market_date or (rows[0]["as_of_date"] if rows else None),
        "count": len(rows),
        "risk_pct": safe_risk_pct,
        "scan_scope": normalized_scope,
        "source_count": len(scoped_tickers) if is_scoped_playbook else None,
        "summary": {
            "trade_count": trade_count,
            "watch_count": watch_count,
            "risk_capped_count": risk_capped_count,
            "stale_excluded_count": stale_excluded_count,
        },
        "rows": rows,
    }


@app.post("/api/strategy/save")
async def save_strategy(request: Request):
    """Save a strategy to the active DSLX directory."""
    data = await request.json()
    name = data.get("name")
    content = data.get("content")

    if not name or not content:
        raise HTTPException(status_code=400, detail="Name and content required")

    # Sanitize name
    name = "".join(c for c in name if c.isalnum() or c in (" ", "_", "-")).strip()
    if not name:
        raise HTTPException(status_code=400, detail="Invalid strategy name")

    try:
        parse_program(str(content))
    except DSLXError as exc:
        raise HTTPException(
            status_code=422, detail=f"Invalid DSLX strategy: {exc}"
        ) from exc

    strat_path = DSLX_STRATEGY_DIRECTORY / f"{name}.dslx"
    try:
        strat_path.parent.mkdir(parents=True, exist_ok=True)
        strat_path.write_text(content, encoding="utf-8")
        return {"status": "success", "message": f"Saved to {strat_path.name}"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/screen")
async def screen(
    request_id: Optional[str] = None,
    strategy: Optional[str] = None,
    dsl_content: Optional[str] = None,
    refresh: bool = False,
    scan_scope: Optional[str] = None,
    exchange: Optional[str] = None,
    ticker_list: Optional[str] = None,
    exclude_overbought: bool = False,
    exclude_weak_liquidity: bool = False,
    exclude_unprofitable: bool = False,
    preset_name: Optional[str] = None,
    lookback_days: int = 30,
    volume_min: float = 0.0,
    volume_max: float = DEFAULT_VOLUME_MAX,
    macd_event_enabled: bool = True,
    rsi_event_enabled: bool = True,
    rsi_filter_enabled: bool = False,
    rsi_filter_min: float = DEFAULT_RSI_CROSS_VALUE,
    stoch_event_enabled: bool = True,
    rsi_min: float = 35.0,
    rsi_max: float = 70.0,
    rsi_cross_value: float = DEFAULT_RSI_CROSS_VALUE,
    rsi_cross_mode: str = DEFAULT_RSI_CROSS_MODE,
    rsi_events: Optional[str] = None,
    stoch_cross_value: float = DEFAULT_STOCH_CROSS_VALUE,
    stoch_cross_mode: str = DEFAULT_STOCH_CROSS_MODE,
    stoch_cross_region: str = DEFAULT_STOCH_CROSS_REGION,
    macd_cross_mode: str = DEFAULT_MACD_CROSS_MODE,
    macd_event_age: int = 45,
    rsi_event_age: int = 90,
    stoch_event_age: int = 15,
    supertrend_event_enabled: bool = DEFAULT_SUPERTREND_EVENT_ENABLED,
    supertrend_cross_mode: str = DEFAULT_SUPERTREND_CROSS_MODE,
    supertrend_event_age: int = 30,
    ema_relationship_enabled: bool = False,
    ema_relationship_fast: int = 10,
    ema_relationship_slow: int = 20,
    ema_relationship_slope: str = "positive",
    ema_relationship_allowance: float = 0.1,
    ema_relationship_fast_slope: str = "positive",
    ema_relationship_slow_slope: str = "positive",
    ema_relationship_cross_mode: str = "cross_up",
    ema_relationship_age: int = 30,
    price_ema_event_enabled: bool = False,
    price_ema_period: int = DEFAULT_PRICE_EMA_PERIOD,
    price_ema_source: str = DEFAULT_PRICE_EMA_SOURCE,
    price_ema_cross_mode: str = DEFAULT_PRICE_EMA_CROSS_MODE,
    price_ema_event_age: int = DEFAULT_PRICE_EMA_EVENT_AGE,
    price_ema_events: str | None = None,
    price_ema_sources: str | None = None,
    ema_flatten_enabled: bool = False,
    ema_flatten_period: int = 20,
    ema_flatten_lookback: int = 5,
    ema_flatten_tolerance: float = 0.1,
    ema_flatten_mode: str = "either",
    ema_flatten_event_age: int = 30,
    volume_spike_enabled: bool = False,
    volume_spike_period: int = 20,
    volume_spike_multiplier: float = 2.0,
    volume_spike_age: int = 5,
    ha_ema_volume_enabled: bool = False,
    ha_ema_volume_ema1_period: int = 20,
    ha_ema_volume_ema1_source: str = "close",
    ha_ema_volume_ema2_period: int = 50,
    ha_ema_volume_ema2_source: str = "close",
    ha_ema_volume_start_field: str = "open",
    ha_ema_volume_start_line: str = "ema2",
    ha_ema_volume_start_relation: str = "above",
    ha_ema_volume_end_field: str = "close",
    ha_ema_volume_end_line: str = "ema1",
    ha_ema_volume_end_relation: str = "above",
    ha_ema_volume_conditions: str | None = None,
    ha_ema_volume_candle_color: str = "green",
    ha_ema_volume_period: int = 20,
    ha_ema_volume_multiplier: float = 2.5,
    ha_ema_volume_event_age: int = 30,
    timeline_order: str | None = None,
    supertrend_period: int = 10,
    supertrend_multiplier: float = 3.0,
    ema_slope_20: str = "any",
    ema_slope_50: str = "any",
    ema_slope_200: str = "any",
    ema_slope_period_1: int = 20,
    ema_slope_period_2: int = 50,
    ema_slope_period_3: int = 200,
    ema_slope_1: str = "any",
    ema_slope_2: str = "any",
    ema_slope_3: str = "any",
    ema_slope_lookback: int = 5,
    ema_slope_flat_tolerance: float = 0.1,
):
    """Run a dynamic screen based on selected strategies or provided DSL."""
    logger.info("=== SCREEN ENDPOINT START ===")
    logger.info(
        "Params: strategy=%s, dsl_content=%s",
        strategy,
        "PROVIDED" if dsl_content else "NONE",
    )
    db = get_db()
    latest_market_date = _latest_market_date_for(db)
    db_path = _db_path_for(db)
    disqualifiers = _normalize_screen_disqualifiers(
        exclude_overbought=exclude_overbought,
        exclude_weak_liquidity=exclude_weak_liquidity,
        exclude_unprofitable=exclude_unprofitable,
    )
    screen_request_id, cancel_event = _begin_cancellable_job("screen", request_id)
    _new_screen_event_run(screen_request_id)
    screen_event_status = "done"

    _set_job_progress(
        "screen",
        "starting",
        pct=0.0,
        label="Screen",
        detail="Preparing screen...",
        active=True,
    )

    try:
        if refresh:
            _refresh_market_data_for_gui(
                source=scan_scope or exchange,
                ticker_list=ticker_list,
                cancel_event=cancel_event,
            )
            _raise_if_cancelled(cancel_event)
            latest_market_date = _latest_market_date_for(db)

        parsed_rsi_events = None
        if rsi_events:
            try:
                candidate_rsi_events = json.loads(rsi_events)
                if isinstance(candidate_rsi_events, list):
                    parsed_rsi_events = candidate_rsi_events
            except (TypeError, ValueError, json.JSONDecodeError):
                logger.warning("Ignoring malformed rsi_events query parameter")

        parsed_price_ema_events = None
        if price_ema_events:
            try:
                candidate_price_ema_events = json.loads(price_ema_events)
                if isinstance(candidate_price_ema_events, list):
                    parsed_price_ema_events = candidate_price_ema_events
            except (TypeError, ValueError, json.JSONDecodeError):
                logger.warning("Ignoring malformed price_ema_events query parameter")

        parsed_price_ema_sources = None
        if price_ema_sources:
            try:
                candidate_price_ema_sources = json.loads(price_ema_sources)
                if isinstance(candidate_price_ema_sources, list):
                    parsed_price_ema_sources = candidate_price_ema_sources
            except (TypeError, ValueError, json.JSONDecodeError):
                logger.warning("Ignoring malformed price_ema_sources query parameter")

        parsed_timeline_order = None
        if timeline_order:
            try:
                candidate_timeline_order = json.loads(timeline_order)
                if isinstance(candidate_timeline_order, list):
                    parsed_timeline_order = candidate_timeline_order
            except (TypeError, ValueError, json.JSONDecodeError):
                logger.warning("Ignoring malformed timeline_order query parameter")

        control_filters = normalize_screen_filters(
            {
                "lookback_days": lookback_days,
                "volume_range": {"min": volume_min, "max": volume_max},
                "macd_event_enabled": macd_event_enabled,
                "rsi_event_enabled": rsi_event_enabled,
                "rsi_filter_enabled": rsi_filter_enabled,
                "rsi_filter_min": rsi_filter_min,
                "stoch_event_enabled": stoch_event_enabled,
                "rsi_cross_value": rsi_cross_value,
                "rsi_cross_mode": rsi_cross_mode,
                "rsi_events": parsed_rsi_events,
                "stoch_cross_value": stoch_cross_value,
                "stoch_cross_mode": stoch_cross_mode,
                "stoch_cross_region": stoch_cross_region,
                "macd_cross_mode": macd_cross_mode,
                "macd_event_age": macd_event_age,
                "rsi_event_age": rsi_event_age,
                "stoch_event_age": stoch_event_age,
                "supertrend_event_enabled": supertrend_event_enabled,
                "supertrend_cross_mode": supertrend_cross_mode,
                "supertrend_event_age": supertrend_event_age,
                "ema_relationship_enabled": ema_relationship_enabled,
                "ema_relationship_fast": ema_relationship_fast,
                "ema_relationship_slow": ema_relationship_slow,
                "ema_relationship_slope": ema_relationship_slope,
                "ema_relationship_allowance": ema_relationship_allowance,
                "ema_relationship_fast_slope": ema_relationship_fast_slope,
                "ema_relationship_slow_slope": ema_relationship_slow_slope,
                "ema_relationship_cross_mode": ema_relationship_cross_mode,
                "ema_relationship_age": ema_relationship_age,
                "price_ema_event_enabled": price_ema_event_enabled,
                "price_ema_period": price_ema_period,
                "price_ema_source": price_ema_source,
                "price_ema_sources": parsed_price_ema_sources,
                "price_ema_cross_mode": price_ema_cross_mode,
                "price_ema_event_age": price_ema_event_age,
                "price_ema_events": parsed_price_ema_events,
                "ema_flatten_enabled": ema_flatten_enabled,
                "ema_flatten_period": ema_flatten_period,
                "ema_flatten_lookback": ema_flatten_lookback,
                "ema_flatten_tolerance": ema_flatten_tolerance,
                "ema_flatten_mode": ema_flatten_mode,
                "ema_flatten_event_age": ema_flatten_event_age,
                "volume_spike_enabled": volume_spike_enabled,
                "volume_spike_period": volume_spike_period,
                "volume_spike_multiplier": volume_spike_multiplier,
                "volume_spike_age": volume_spike_age,
                "ha_ema_volume_enabled": ha_ema_volume_enabled,
                "ha_ema_volume_ema1_period": ha_ema_volume_ema1_period,
                "ha_ema_volume_ema1_source": ha_ema_volume_ema1_source,
                "ha_ema_volume_ema2_period": ha_ema_volume_ema2_period,
                "ha_ema_volume_ema2_source": ha_ema_volume_ema2_source,
                "ha_ema_volume_start_field": ha_ema_volume_start_field,
                "ha_ema_volume_start_line": ha_ema_volume_start_line,
                "ha_ema_volume_start_relation": ha_ema_volume_start_relation,
                "ha_ema_volume_end_field": ha_ema_volume_end_field,
                "ha_ema_volume_end_line": ha_ema_volume_end_line,
                "ha_ema_volume_end_relation": ha_ema_volume_end_relation,
                "ha_ema_volume_conditions": ha_ema_volume_conditions,
                "ha_ema_volume_candle_color": ha_ema_volume_candle_color,
                "ha_ema_volume_period": ha_ema_volume_period,
                "ha_ema_volume_multiplier": ha_ema_volume_multiplier,
                "ha_ema_volume_event_age": ha_ema_volume_event_age,
                "timeline_order": parsed_timeline_order,
                "chart_ta": {
                    "supertrend_period": supertrend_period,
                    "supertrend_multiplier": supertrend_multiplier,
                },
                "ema_slope_20": ema_slope_20,
                "ema_slope_50": ema_slope_50,
                "ema_slope_200": ema_slope_200,
                "ema_slope_period_1": ema_slope_period_1,
                "ema_slope_period_2": ema_slope_period_2,
                "ema_slope_period_3": ema_slope_period_3,
                "ema_slope_1": ema_slope_1,
                "ema_slope_2": ema_slope_2,
                "ema_slope_3": ema_slope_3,
                "ema_slope_lookback": ema_slope_lookback,
                "ema_slope_flat_tolerance": ema_slope_flat_tolerance,
            }
        )

        # Priority: 1. Provided DSL content (from Lab), 2. Named strategy (from dropdown)
        content = ""
        if dsl_content:
            content = dsl_content
            logger.info("Using provided DSL, length: %d chars", len(content))
        elif strategy:
            content = load_strategy_content(strategy)
            logger.info(
                "Loaded strategy '%s', length: %d chars",
                strategy,
                len(content) if content else 0,
            )

        if not content:
            tickers = list(_cached_screen_universe(db_path, latest_market_date))
            tickers = filter_tickers_by_exchange_and_list(
                tickers,
                exchange=exchange,
                ticker_list=ticker_list,
                scan_scope=scan_scope,
            )
            if _normalize_market_source(scan_scope or exchange or "xetra") == "nasdaq":
                tickers = filter_low_vitality_nasdaq_tickers(
                    db_path=db_path,
                    latest_market_date=latest_market_date,
                    tickers=tickers,
                )
            control_signature = json.dumps(
                control_filters,
                sort_keys=True,
                separators=(",", ":"),
            )
            cache_key = _screen_request_signature(
                strategy_name=_normalize_screen_preset_name(preset_name or "controls"),
                strategy_text=control_signature,
                latest_market_date=latest_market_date,
                scan_scope=scan_scope,
                exchange=exchange,
                ticker_list=ticker_list,
                tickers=tickers,
                fallback_mode=False,
                disqualifiers=disqualifiers,
                database_mtime_ns=Path(db_path).stat().st_mtime_ns,
            )
            cache_path = _screen_cache_dir() / f"{cache_key}.pkl"
            if not refresh and cache_path.exists():
                cached_mtime_ns = cache_path.stat().st_mtime_ns
                cached_payload = _load_cached_screen_result(cache_key, cached_mtime_ns)
                if cached_payload is not None:
                    _set_job_progress(
                        "screen",
                        "done",
                        pct=100.0,
                        label="Screen",
                        detail="Loaded cached results",
                        active=False,
                    )
                    return _json_safe_value(cached_payload)

            logger.info("No strategy/DSL, using control-based recent-event screen")
            logger.info("Control screen universe built: %d tickers", len(tickers))
            if not tickers:
                _set_job_progress(
                    "screen",
                    "done",
                    pct=100.0,
                    label="Screen",
                    detail="No tickers selected",
                    active=False,
                )
                return {
                    "matches": [],
                    "errors": [],
                    "total_errors": 0,
                    "total_candidates": 0,
                }
            payload = await asyncio.to_thread(
                screen_with_controls,
                db_path=db_path,
                tickers=tickers,
                latest_market_date=latest_market_date,
                filters=control_filters,
                metadata_map=_cached_etf_metadata_map(),
                cancel_event=cancel_event,
            )
            _raise_if_cancelled(cancel_event)
            filtered_matches: list[dict[str, object]] = []
            for match in payload.get("matches", []):
                if not isinstance(match, dict):
                    continue
                if disqualifiers.get("exclude_weak_liquidity"):
                    recent_avg_volume = _safe_float(match.get("recent_avg_volume"), 0.0)
                    close_value = _safe_float(match.get("close"), 0.0)
                    if (
                        recent_avg_volume < SCREEN_MIN_RECENT_AVG_VOLUME
                        or (recent_avg_volume * close_value)
                        < SCREEN_MIN_RECENT_AVG_DOLLAR_VOLUME
                    ):
                        continue
                if disqualifiers.get("exclude_unprofitable"):
                    profit_snapshot = _ticker_profitability_snapshot(
                        str(match.get("ticker", ""))
                    )
                    if (
                        not bool(profit_snapshot.get("is_fund"))
                        and profit_snapshot.get("is_profitable") is False
                    ):
                        continue
                filtered_matches.append(match)
            payload["matches"] = filtered_matches
            payload["total_candidates"] = len(filtered_matches)
            payload["preset_name"] = _normalize_screen_preset_name(
                preset_name or "Custom Controls"
            )
            payload["strategy_name"] = str(payload["preset_name"])
            for match in payload["matches"]:
                if isinstance(match, dict):
                    match.setdefault("strategy", payload["strategy_name"])
            payload = _json_safe_value(payload)
            _save_cached_screen_result(cache_key, payload)
            _set_job_progress(
                "screen",
                "done",
                pct=100.0,
                label="Screen",
                detail=f"{len(filtered_matches)} matches found",
                active=False,
            )
            return payload

        if re.match(r"^\s*(?:universe|strategy)\b", content, re.IGNORECASE):
            program = DSLXProgramInterpreter(content)
            metadata_map = _cached_etf_metadata_map()
            normalized_dslx_scope = _normalize_market_source(
                scan_scope or exchange or "xetra"
            )
            if normalized_dslx_scope == "nasdaq":
                selected_catalogue = list(
                    _load_metadata_file_map(NASDAQ_METADATA_PATH).keys()
                )
            elif normalized_dslx_scope == "list":
                selected_catalogue = list(
                    _cached_backtest_universe(db_path, latest_market_date)
                )
            else:
                selected_catalogue = list(
                    _cached_screen_universe(db_path, latest_market_date)
                )
            catalogue_tickers = {str(ticker).upper() for ticker in selected_catalogue}
            selected_tickers = filter_tickers_by_exchange_and_list(
                selected_catalogue,
                exchange=exchange,
                ticker_list=ticker_list,
                scan_scope=scan_scope,
            )
            source_tickers: dict[str, list[str]] = {
                "universe.selected": selected_tickers,
            }
            custom_universes = {
                definition.name for definition in program.program.universes
            }
            declared_sources = [
                definition.source for definition in program.program.universes
            ] + [definition.source for definition in program.program.strategies]
            for source in declared_sources:
                if source == "universe.selected":
                    continue
                source_name = source.removeprefix("universe.")
                if source_name in custom_universes:
                    continue
                if source_name not in {"etfs", "xetra", "nasdaq", "sweden", "norway", "denmark"}:
                    raise DSLXError(f"Unsupported dashboard source '{source}'")
                source_catalogue = (
                    list(_load_metadata_file_map(NASDAQ_METADATA_PATH).keys())
                    if source_name == "nasdaq"
                    else filter_tickers_by_exchange_and_list(
                        list(_cached_screen_universe(db_path, latest_market_date)),
                        exchange=source_name,
                        ticker_list=None,
                        scan_scope=source_name,
                    )
                )
                catalogue_tickers.update(
                    str(ticker).upper() for ticker in source_catalogue
                )
                source_tickers[source] = (
                    filter_tickers_by_exchange_and_list(
                        source_catalogue,
                        exchange="nasdaq",
                        ticker_list=None,
                        scan_scope="nasdaq",
                    )
                    if source_name == "nasdaq"
                    else source_catalogue
                )

            cache_tickers = sorted(
                {
                    str(ticker).upper()
                    for source_items in source_tickers.values()
                    for ticker in source_items
                }
            )
            database_path = Path(db_path)
            cache_key = _screen_request_signature(
                strategy_name=",".join(
                    definition.name for definition in program.program.strategies
                ),
                strategy_text=content,
                latest_market_date=latest_market_date,
                scan_scope=scan_scope,
                exchange=exchange,
                ticker_list=ticker_list,
                tickers=cache_tickers,
                fallback_mode=False,
                disqualifiers=disqualifiers,
                database_mtime_ns=(
                    database_path.stat().st_mtime_ns if database_path.exists() else 0
                ),
            )
            cache_path = _screen_cache_dir() / f"{cache_key}.pkl"
            if not refresh and cache_path.exists():
                cached_payload = _load_cached_screen_result(
                    cache_key, cache_path.stat().st_mtime_ns
                )
                if cached_payload is not None:
                    _set_job_progress(
                        "screen",
                        "done",
                        pct=100.0,
                        label="Screen",
                        detail="Loaded cached DSLX results",
                        active=False,
                    )
                    return _json_safe_value(cached_payload)

            total_frames_to_load = sum(len(items) for items in source_tickers.values())
            loaded_frame_count = 0
            stale_symbols: set[str] = set()

            def source_requires_nasdaq_freshness(source_name: str) -> bool:
                return source_name == "universe.nasdaq" or (
                    source_name == "universe.selected"
                    and normalized_dslx_scope == "nasdaq"
                )

            def frame_reaches_reference_date(frame: pd.DataFrame) -> bool:
                if not latest_market_date:
                    return True
                columns = {str(column).lower(): column for column in frame.columns}
                date_column = columns.get("date")
                if date_column is None or frame.empty:
                    return False
                observed = pd.to_datetime(frame[date_column], errors="coerce").max()
                required = pd.to_datetime(latest_market_date, errors="coerce")
                if pd.isna(observed) or pd.isna(required):
                    return False
                return (
                    pd.Timestamp(observed).normalize()
                    >= pd.Timestamp(required).normalize()
                )

            def load_frames(
                database,
                tickers_to_load: list[str],
                *,
                require_nasdaq_freshness: bool = False,
            ) -> dict[str, pd.DataFrame]:
                nonlocal loaded_frame_count
                bulk_loader = getattr(database, "get_ohlcv_frames", None)
                if callable(bulk_loader) and len(tickers_to_load) > 1:
                    loaded = bulk_loader(tickers_to_load)
                else:
                    loaded = {}
                for ticker in tickers_to_load:
                    _raise_if_cancelled(cancel_event)
                    if ticker not in loaded:
                        frame = database.get_etf_data(ticker)
                        if not frame.empty:
                            loaded[ticker] = frame
                    if (
                        require_nasdaq_freshness
                        and ticker in loaded
                        and not frame_reaches_reference_date(loaded[ticker])
                    ):
                        stale_symbols.add(str(ticker).upper())
                        loaded.pop(ticker, None)
                    loaded_frame_count += 1
                    if loaded_frame_count == 1 or loaded_frame_count % 25 == 0:
                        pct = (
                            5.0
                            + (loaded_frame_count / max(1, total_frames_to_load)) * 35.0
                        )
                        detail = (
                            f"Loading cached data {loaded_frame_count}/"
                            f"{total_frames_to_load}"
                        )
                        _set_job_progress(
                            "screen",
                            "loading",
                            pct=pct,
                            label="Screen",
                            detail=detail,
                            active=True,
                        )
                        _append_screen_event(
                            screen_request_id,
                            "progress",
                            {
                                "pct": pct,
                                "phase": "loading",
                                "phase_pct": (
                                    loaded_frame_count
                                    / max(1, total_frames_to_load)
                                    * 100.0
                                ),
                                "detail": detail,
                            },
                        )
                return loaded

            def build_match_payload(match) -> dict[str, object]:
                return {
                    **match.as_dict(),
                    "name": str(
                        metadata_map.get(match.ticker.upper(), {}).get("name")
                        or match.ticker
                    ),
                    "status": (
                        "Entry Signal"
                        if match.age == 0
                        else f"Recent Entry ({match.age}d)"
                    ),
                    "days_since_entry": match.age,
                }

            def publish_match(match) -> None:
                _append_screen_event(
                    screen_request_id,
                    "match",
                    {"match": build_match_payload(match)},
                )

            def publish_progress(ticker: str, completed: int, total: int) -> None:
                if completed not in {1, total} and completed % 10 != 0:
                    return
                pct = 40.0 + (completed / max(1, total)) * 55.0
                detail = f"Evaluated {completed}/{total}, last {ticker}"
                _set_job_progress(
                    "screen",
                    "evaluating",
                    pct=pct,
                    label="Screen",
                    detail=detail,
                    active=True,
                )
                _append_screen_event(
                    screen_request_id,
                    "progress",
                    {
                        "pct": pct,
                        "phase": "evaluating",
                        "phase_pct": completed / max(1, total) * 100.0,
                        "detail": detail,
                    },
                )

            def run_program():
                # SQLite connections are thread-affine. The endpoint has
                # already used ``db`` on its request thread, so the worker must
                # open and close its own connection instead of capturing it.
                worker_db = (
                    MarketDatabase(db_path=db_path)
                    if isinstance(db, MarketDatabase)
                    else db  # Lightweight test doubles do not own SQLite handles.
                )
                try:
                    if set(source_tickers) == {"universe.selected"}:
                        selected_frames: dict[str, pd.DataFrame] = {}
                        streamed_lists: dict[str, list[object]] = {
                            name: [] for name in program.program.shows
                        }
                        streamed_stats = {
                            "supplied_symbols": 0,
                            "liquidity_rejected_symbols": 0,
                            "evaluated_symbols": 0,
                        }
                        selected_items = source_tickers["universe.selected"]
                        completed = 0
                        stream_chunk_size = (
                            50
                            if callable(getattr(worker_db, "get_ohlcv_frames", None))
                            else 1
                        )
                        for offset in range(0, len(selected_items), stream_chunk_size):
                            _raise_if_cancelled(cancel_event)
                            chunk = selected_items[offset : offset + stream_chunk_size]
                            chunk_frames = load_frames(
                                worker_db,
                                chunk,
                                require_nasdaq_freshness=(
                                    source_requires_nasdaq_freshness(
                                        "universe.selected"
                                    )
                                ),
                            )
                            selected_frames.update(chunk_frames)
                            chunk_start = completed
                            highest_reported = chunk_start

                            def publish_chunk_progress(
                                ticker: str,
                                chunk_completed: int,
                                _chunk_total: int,
                            ) -> None:
                                nonlocal highest_reported
                                global_completed = min(
                                    chunk_start + chunk_completed,
                                    chunk_start + len(chunk),
                                )
                                if global_completed <= highest_reported:
                                    return
                                highest_reported = global_completed
                                publish_progress(
                                    ticker, global_completed, len(selected_items)
                                )

                            if chunk_frames:
                                ticker_lists = program.run(
                                    selected=chunk_frames,
                                    universes={"universe.selected": chunk_frames},
                                    cancel_check=lambda: _raise_if_cancelled(
                                        cancel_event
                                    ),
                                    match_callback=publish_match,
                                    progress_callback=publish_chunk_progress,
                                )
                                for name, match_list in ticker_lists.items():
                                    streamed_lists.setdefault(name, []).extend(
                                        match_list
                                    )
                                for key in streamed_stats:
                                    streamed_stats[key] += int(
                                        program.last_run_stats.get(key, 0)
                                    )
                            completed += len(chunk)
                            if completed > highest_reported:
                                publish_progress(
                                    chunk[-1], completed, len(selected_items)
                                )
                        return (
                            {"universe.selected": selected_frames},
                            streamed_lists,
                            streamed_stats,
                        )

                    frames = {
                        source_name: load_frames(
                            worker_db,
                            tickers_to_load,
                            require_nasdaq_freshness=(
                                source_requires_nasdaq_freshness(source_name)
                            ),
                        )
                        for source_name, tickers_to_load in source_tickers.items()
                    }
                    shown_lists = program.run(
                        selected=frames["universe.selected"],
                        universes=frames,
                        cancel_check=lambda: _raise_if_cancelled(cancel_event),
                        match_callback=publish_match,
                        progress_callback=publish_progress,
                    )
                    return frames, shown_lists, dict(program.last_run_stats)
                finally:
                    if worker_db is not db:
                        worker_db.close()

            frames_by_source, shown, run_stats = await asyncio.to_thread(run_program)
            matches = [
                build_match_payload(match)
                for match_list in shown.values()
                for match in match_list
            ]
            payload = {
                "matches": matches,
                "errors": [],
                "total_errors": 0,
                "total_candidates": sum(
                    len(frames) for frames in frames_by_source.values()
                ),
                "universe_counts": {
                    "catalogue_symbols": len(catalogue_tickers),
                    "host_eligible_symbols": len(cache_tickers),
                    "symbols_with_usable_data": int(
                        run_stats.get("supplied_symbols", 0)
                    ),
                    "stale_symbols_rejected": len(stale_symbols),
                    "required_market_date": (
                        latest_market_date
                        if normalized_dslx_scope == "nasdaq"
                        or "universe.nasdaq" in source_tickers
                        else None
                    ),
                    "dslx_liquidity_rejected": int(
                        run_stats.get("liquidity_rejected_symbols", 0)
                    ),
                    "strategy_evaluated": int(run_stats.get("evaluated_symbols", 0)),
                },
                "strategy_name": ", ".join(match["strategy"] for match in matches[:1])
                or "DSLX",
            }
            payload = _json_safe_value(payload)
            _save_cached_screen_result(cache_key, payload)
            _set_job_progress(
                "screen",
                "done",
                pct=100.0,
                label="Screen",
                detail=f"{len(matches)} DSLX matches found",
                active=False,
            )
            return payload

        strategy_spec = parse_dsl_content(content)
        final_entry = strategy_spec["entry"]
        final_exit = strategy_spec["exit"]
        match_strategy_name = str(strategy or "Editor Draft").strip() or "Editor Draft"
        logger.info(
            "Strategy parsed. Entry script length: %d, Exit script length: %d, max_days=%s",
            len(final_entry),
            len(final_exit),
            strategy_spec.get("max_days"),
        )

        tickers = list(_cached_screen_universe(db_path, latest_market_date))
        tickers = filter_tickers_by_exchange_and_list(
            tickers,
            exchange=exchange,
            ticker_list=ticker_list,
            scan_scope=scan_scope,
        )
        if _normalize_market_source(scan_scope or exchange or "xetra") == "nasdaq":
            tickers = filter_low_vitality_nasdaq_tickers(
                db_path=db_path,
                latest_market_date=latest_market_date,
                tickers=tickers,
            )
        logger.info("Ticker universe built: %d tickers to screen", len(tickers))
        metadata_map = _cached_etf_metadata_map()
        if not tickers:
            _set_job_progress(
                "screen",
                "done",
                pct=100.0,
                label="Screen",
                detail="No tickers selected",
                active=False,
            )
            return {
                "matches": [],
                "errors": [],
                "total_errors": 0,
                "total_candidates": 0,
            }
        cache_key = _screen_request_signature(
            strategy_name=strategy
            or (strategy_spec.get("name") if isinstance(strategy_spec, dict) else ""),
            strategy_text=content,
            latest_market_date=latest_market_date,
            scan_scope=scan_scope,
            exchange=exchange,
            ticker_list=ticker_list,
            tickers=tickers,
            fallback_mode=False,
            disqualifiers=disqualifiers,
            database_mtime_ns=Path(db_path).stat().st_mtime_ns,
        )
        cache_path = _screen_cache_dir() / f"{cache_key}.pkl"
        if not refresh and cache_path.exists():
            cached_mtime_ns = cache_path.stat().st_mtime_ns
            cached_payload = _load_cached_screen_result(cache_key, cached_mtime_ns)
            if cached_payload is not None:
                _set_job_progress(
                    "screen",
                    "done",
                    pct=100.0,
                    label="Screen",
                    detail="Loaded cached results",
                    active=False,
                )
                return cached_payload
        # Run backtest for current status
        bt = Backtester()
        logger.info("Starting parallel backtest for %d tickers", len(tickers))
        run_kwargs = {
            "days": 200,
            "strategy_kwargs": {"entry_script": final_entry, "exit_script": final_exit},
        }
        if "max_workers" in inspect.signature(bt.run_parallel_backtest).parameters:
            run_kwargs["max_workers"] = 8
        if "show_progress" in inspect.signature(bt.run_parallel_backtest).parameters:
            run_kwargs["show_progress"] = True
        if (
            "task_timeout_seconds"
            in inspect.signature(bt.run_parallel_backtest).parameters
        ):
            run_kwargs["task_timeout_seconds"] = 45
        if (
            "progress_callback"
            in inspect.signature(bt.run_parallel_backtest).parameters
        ):
            run_kwargs["progress_callback"] = _update_job_progress
        if "cancel_event" in inspect.signature(bt.run_parallel_backtest).parameters:
            run_kwargs["cancel_event"] = cancel_event
        results = await asyncio.to_thread(
            bt.run_parallel_backtest,
            tickers,
            bt.scripted_strategy,
            **run_kwargs,
        )
        _raise_if_cancelled(cancel_event)
        logger.info(
            "Backtest complete, processing %d results", len(results) if results else 0
        )

        # Filter for currently active signals. Strategies with MAX_DAYS opt into
        # movie-scan style recency; otherwise we preserve the stricter latest-bar behavior.
        matches = []
        errors = []
        for idx, res in enumerate(results):
            if not res:
                continue

            ticker = res.get("ticker", "UNKNOWN")
            if "error" in res:
                logger.debug("Backtest error for %s: %s", ticker, res["error"])
                errors.append({"ticker": ticker, "error": res["error"]})
                continue

            df = res.get("df")
            if df is None or df.empty:
                logger.debug("No data for %s", ticker)
                errors.append(
                    {"ticker": ticker, "error": "No data or empty strategy result"}
                )
                continue

            # Align with CLI behavior: a match is an active entry signal on the latest bar.
            try:
                last_row = df.iloc[-1]
                latest_signal = last_row.get("signal", last_row.get("Signal", 0))
                strategy_max_days = strategy_spec.get("max_days")
                candle_age_operator = str(
                    strategy_spec.get("candle_age_operator", "LTE")
                ).upper()
                recent_days = None
                if strategy_max_days is not None:
                    recent_days = find_recent_entry_days(
                        df,
                        strategy_spec,
                        max_days=int(strategy_max_days),
                    )
                    if recent_days is not None and candle_age_operator == "EQ":
                        recent_days = (
                            recent_days
                            if int(recent_days) == int(strategy_max_days)
                            else None
                        )
                    is_match = recent_days is not None
                else:
                    is_match = latest_signal == 1
                    if is_match:
                        recent_days = 0

                # Additional metadata for the UI
                prev_row = df.iloc[-2] if len(df) > 1 else last_row

                if is_match:
                    # Handle possible column name variations (database vs dataframe)
                    close_val = _safe_float(
                        (
                            last_row["close"]
                            if "close" in last_row
                            else last_row.get("Close", 0)
                        ),
                        0.0,
                    )
                    vol_val = _safe_float(
                        (
                            last_row["volume"]
                            if "volume" in last_row
                            else last_row.get("Volume", 0)
                        ),
                        0.0,
                    )
                    prev_close = _safe_float(
                        (
                            prev_row["close"]
                            if "close" in prev_row
                            else prev_row.get("Close", 0)
                        ),
                        0.0,
                    )
                    change_pct = _safe_float(
                        ((close_val / prev_close) - 1) * 100 if prev_close else 0, 0.0
                    )
                    ema_50_slope_val = _safe_float(last_row.get("ema_50_slope"), 0.0)
                    # DSL expressions such as rsi(14) are materialised by
                    # the backtester as rsi_14, while control screens use
                    # the plain rsi column. Support both representations so
                    # the match card shows the actual latest RSI value.
                    rsi_val = _safe_float(
                        next(
                            (
                                last_row.get(column)
                                for column in ("rsi", "RSI", "rsi_14", "RSI_14")
                                if column in last_row.index
                            ),
                            None,
                        ),
                        None,
                    )
                    liquidity_snapshot = _recent_liquidity_snapshot(df)
                    metadata = metadata_map.get(str(ticker).upper(), {})
                    candidate = {
                        "strategy": match_strategy_name,
                        "ticker": ticker,
                        "name": str(metadata.get("name") or ticker).strip() or ticker,
                        "close": close_val,
                        "volume": vol_val,
                        "status": (
                            "Entry Signal"
                            if int(recent_days or 0) == 0
                            else f"Recent Entry ({int(recent_days)}d)"
                        ),
                        "return_pct": _safe_float(res.get("total_return_pct", 0), 0.0),
                        "change_pct": change_pct,
                        "ema_50_slope": ema_50_slope_val,
                        "days_since_entry": int(recent_days or 0),
                        "rsi": rsi_val,
                        "recent_avg_volume": round(
                            float(liquidity_snapshot["recent_avg_volume"]), 2
                        ),
                        "recent_avg_dollar_volume": round(
                            float(liquidity_snapshot["recent_avg_dollar_volume"]), 2
                        ),
                    }
                    if _match_is_disqualified(candidate, df, disqualifiers):
                        continue
                    matches.append(candidate)
                    logger.info(
                        "Match found: %s (days_since_entry=%s, max_days=%s)",
                        ticker,
                        recent_days,
                        strategy_max_days,
                    )
            except Exception as e:
                logger.error(
                    "Error processing ticker %s: %s", ticker, str(e), exc_info=True
                )
                errors.append({"ticker": ticker, "error": str(e)})

        # Rank by composite breakdown-quality score
        matches = _rank_matches(matches)
        logger.info(
            "Screen complete. Matches: %d, Errors: %d", len(matches), len(errors)
        )
        _set_job_progress(
            "screen",
            "done",
            pct=100.0,
            label="Screen",
            detail=f"{len(matches)} matches found",
            active=False,
        )

        # Return matched tickers along with errors for the UI
        payload = {
            "matches": matches,
            "errors": errors[:50],  # Limit errors returned to UI
            "total_errors": len(errors),
            "total_candidates": len(tickers),
        }
        _save_cached_screen_result(cache_key, payload)
        return payload

    except DashboardJobCancelled:
        screen_event_status = "cancelled"
        logger.info("Screen run %s cancelled by user", screen_request_id)
        _set_job_progress(
            "screen",
            "cancelled",
            pct=_finite_number(_JOB_PROGRESS_STATE.get("pct"), 0.0),
            label="Screen",
            detail="Screen run stopped",
            active=False,
        )
        return JSONResponse(
            status_code=409,
            content={
                "cancelled": True,
                "matches": [],
                "errors": [],
                "total_errors": 0,
                "total_candidates": 0,
            },
        )
    except KeyboardInterrupt:
        screen_event_status = "failed"
        logger.warning("Screen run interrupted by KeyboardInterrupt", exc_info=True)
        _set_job_progress(
            "screen",
            "failed",
            pct=100.0,
            label="Screen",
            detail="Screen run interrupted",
            active=False,
            error="Screen run interrupted",
        )
        return JSONResponse(
            status_code=503,
            content={
                "matches": [],
                "errors": [{"ticker": "SYSTEM", "error": "Screen run interrupted"}],
                "total_errors": 1,
                "total_candidates": 0,
            },
        )
    except DSLXError as e:
        screen_event_status = "failed"
        detail = f"Invalid DSLX strategy: {e}"
        logger.warning("Screen DSLX validation failed: %s", e)
        _set_job_progress(
            "screen",
            "failed",
            pct=100.0,
            label="Screen",
            detail=detail,
            active=False,
            error=detail,
        )
        return JSONResponse(
            status_code=422,
            content={
                "detail": detail,
                "matches": [],
                "errors": [{"ticker": "DSLX", "error": detail}],
                "total_errors": 1,
                "total_candidates": 0,
            },
        )
    except Exception as e:
        screen_event_status = "failed"
        logger.error("Screen endpoint failed: %s", str(e), exc_info=True)
        _set_job_progress(
            "screen",
            "failed",
            pct=100.0,
            label="Screen",
            detail=str(e),
            active=False,
            error=str(e),
        )
        return JSONResponse(
            status_code=500,
            content={
                "matches": [],
                "errors": [{"ticker": "SYSTEM", "error": str(e)}],
                "total_errors": 1,
                "total_candidates": 0,
            },
        )
    finally:
        _finish_screen_event_run(screen_request_id, screen_event_status)
        _finish_cancellable_job("screen", screen_request_id)
        if hasattr(db, "close"):
            db.close()


@app.post("/api/screen/export")
async def export_screen_results(request: Request):
    """Write the current top matches to CSV and return it as a download."""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {exc}")

    matches = payload.get("matches")
    if not isinstance(matches, list) or not matches:
        raise HTTPException(status_code=400, detail="matches must be a non-empty array")

    normalized_matches: list[dict[str, object]] = []
    for item in matches:
        if isinstance(item, dict):
            normalized_matches.append(item)

    if not normalized_matches:
        raise HTTPException(status_code=400, detail="matches must contain objects")

    strategy_name = str(
        payload.get("strategy_name") or payload.get("strategy") or "Top Matches"
    ).strip()
    scan_scope = str(payload.get("scan_scope") or "").strip()
    exchange = str(payload.get("exchange") or "").strip()
    ticker_list = str(payload.get("ticker_list") or "").strip()

    csv_path = _write_top_matches_csv(
        normalized_matches,
        strategy_name=strategy_name,
        scan_scope=scan_scope,
        exchange=exchange,
        ticker_list=ticker_list,
    )
    frame = _build_top_matches_export_frame(
        normalized_matches,
        strategy_name=strategy_name,
        scan_scope=scan_scope,
        exchange=exchange,
        ticker_list=ticker_list,
    )
    csv_buffer = StringIO()
    frame.to_csv(csv_buffer, index=False)
    csv_text = csv_buffer.getvalue()

    download_name = csv_path.name
    logger.info("Top matches exported to %s", csv_path)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "X-Export-Path": str(csv_path),
        },
    )


@app.post("/api/screen/export/google")
async def export_screen_results_to_google_drive(request: Request):
    """Upload the current top matches into Google Drive as a native Sheet."""
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {exc}")

    matches = payload.get("matches")
    if not isinstance(matches, list) or not matches:
        raise HTTPException(status_code=400, detail="matches must be a non-empty array")

    normalized_matches: list[dict[str, object]] = []
    for item in matches:
        if isinstance(item, dict):
            normalized_matches.append(item)

    if not normalized_matches:
        raise HTTPException(status_code=400, detail="matches must contain objects")

    strategy_name = str(
        payload.get("strategy_name") or payload.get("strategy") or "Top Matches"
    ).strip()
    scan_scope = str(payload.get("scan_scope") or "").strip()
    exchange = str(payload.get("exchange") or "").strip()
    ticker_list = str(payload.get("ticker_list") or "").strip()
    disqualifiers = _normalize_screen_disqualifiers(
        **(
            payload.get("disqualifiers")
            if isinstance(payload.get("disqualifiers"), dict)
            else {}
        )
    )

    try:
        result = _export_top_matches_to_google_drive(
            normalized_matches,
            strategy_name=strategy_name,
            scan_scope=scan_scope,
            exchange=exchange,
            ticker_list=ticker_list,
            disqualifiers=disqualifiers,
        )
    except GoogleDriveExportError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Google Drive export failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    logger.info(
        "Top matches exported to Google Drive sheet %s",
        result.get("spreadsheet_id"),
    )
    return {
        "status": "success",
        "provider": "google_sheets",
        **_json_safe_value(result),
    }


def _execute_sliding_window_research(
    *,
    scan_scope: str | None,
    ticker_list: str | None,
    target_return_pct: float,
    max_window_days: int,
    history_years: int | None,
    entry_strategy: str | None = None,
    entry_interpreter: DSLXInterpreter | None = None,
) -> dict[str, object]:
    """Run bounded batches so progress and memory use follow the ticker universe."""
    db = get_db()
    try:
        if entry_strategy and entry_interpreter is None:
            content = load_strategy_content(entry_strategy)
            if not content:
                raise ValueError("Selected DSLX entry strategy is unavailable")
            entry_interpreter = DSLXInterpreter.from_program(content)
        _set_job_progress(
            "sliding-window-research",
            "resolving-universe",
            pct=1.0,
            label="Sliding-window research",
            detail="Resolving ticker universe...",
            active=True,
            payload={"phase_pct": 10.0},
        )
        tickers = _resolve_shortlist_universe(
            db=db,
            scan_scope=scan_scope,
            ticker_list=ticker_list,
            apply_nasdaq_vitality_filter=entry_interpreter is None,
        )
        if not tickers:
            raise ValueError("The selected universe contains no eligible tickers")

        result_frames: list[pd.DataFrame] = []
        summary: dict[str, int | float] = {
            "entry_matches": 0,
            "entry_cache_hits": 0,
            "entry_cache_misses": 0,
            "tickers_missing_entry_data": 0,
            "tickers_scanned": 0,
            "tickers_with_data": 0,
            "successful_windows": 0,
            "failed_windows": 0,
            "unresolved_windows": 0,
            "skipped_insufficient_history": 0,
            "median_days_to_target": 0.0,
            "cache_hits": 0,
            "cache_misses": 0,
        }
        total_tickers = len(tickers)
        completed_tickers = 0
        batch_size = 50
        latest_market_date = _latest_market_date_for(db) or "unknown"
        latest_dates_getter = getattr(db, "get_ticker_market_revisions", None)
        if not callable(latest_dates_getter):
            latest_dates_getter = getattr(db, "get_ticker_latest_dates", None)
        try:
            ticker_revisions = (
                latest_dates_getter() if callable(latest_dates_getter) else {}
            )
        except Exception:
            ticker_revisions = {}

        def progress_payload(
            counters: dict[str, int | float], *, phase_pct: float
        ) -> dict[str, object]:
            rates = calculate_research_rates(
                int(counters["successful_windows"]),
                int(counters["failed_windows"]),
            )
            return {
                "completed": completed_tickers,
                "total": total_tickers,
                "entry_strategy": entry_strategy,
                "tickers_completed": completed_tickers,
                "successful_windows": int(counters["successful_windows"]),
                "entry_matches": int(counters["entry_matches"]),
                "entry_cache_hits": int(counters["entry_cache_hits"]),
                "entry_cache_misses": int(counters["entry_cache_misses"]),
                "tickers_missing_entry_data": int(
                    counters["tickers_missing_entry_data"]
                ),
                "failed_windows": int(counters["failed_windows"]),
                "unresolved_windows": int(counters["unresolved_windows"]),
                "skipped_insufficient_history": int(
                    counters["skipped_insufficient_history"]
                ),
                "cache_hits": int(counters["cache_hits"]),
                "cache_misses": int(counters["cache_misses"]),
                "phase_pct": phase_pct,
                **rates,
            }

        for offset in range(0, total_tickers, batch_size):
            batch = tickers[offset : offset + batch_size]
            _set_job_progress(
                "sliding-window-research",
                "loading-data",
                pct=5.0 + 90.0 * completed_tickers / total_tickers,
                label="Sliding-window research",
                detail=(
                    f"Loading data for tickers {offset + 1}-"
                    f"{min(offset + len(batch), total_tickers)} of {total_tickers}..."
                ),
                active=True,
                payload=progress_payload(summary, phase_pct=25.0),
            )
            prepared_frames: dict[str, pd.DataFrame] = {}
            cache_misses: list[str] = []
            for ticker in batch:
                revision = str(ticker_revisions.get(ticker) or latest_market_date)
                cached = PREPARED_FRAME_CACHE.get(ticker, revision)
                if cached is None:
                    cache_misses.append(ticker)
                    summary["cache_misses"] = int(summary["cache_misses"]) + 1
                else:
                    prepared_frames[ticker] = cached
                    summary["cache_hits"] = int(summary["cache_hits"]) + 1

            loaded = db.get_ohlcv_frames(cache_misses) if cache_misses else {}
            for ticker in cache_misses:
                revision = str(ticker_revisions.get(ticker) or latest_market_date)
                prepared = prepare_research_frame(loaded.get(ticker, pd.DataFrame()))
                PREPARED_FRAME_CACHE.put(ticker, revision, prepared)
                prepared_frames[ticker] = prepared.copy(deep=True)

            for ticker_in_batch, ticker in enumerate(batch, start=1):
                last_published_completed = -1

                def publish_window(local: dict[str, int]) -> None:
                    nonlocal last_published_completed
                    local_completed = int(local["successful_windows"]) + int(
                        local["failed_windows"]
                    )
                    if local_completed == last_published_completed:
                        return
                    if local_completed % 10 and local_completed != 1:
                        return
                    last_published_completed = local_completed
                    live = dict(summary)
                    for key in (
                        "entry_matches",
                        "successful_windows",
                        "failed_windows",
                        "unresolved_windows",
                    ):
                        live[key] = int(summary[key]) + int(local[key])
                    payload = progress_payload(
                        live,
                        phase_pct=100.0 * ticker_in_batch / max(1, len(batch)),
                    )
                    payload["active_ticker"] = ticker
                    _set_job_progress(
                        "sliding-window-research",
                        "scanning-windows",
                        pct=5.0 + 90.0 * completed_tickers / total_tickers,
                        label="Sliding-window research",
                        detail=(
                            f"Scanning {ticker} · {payload['windows_completed']} "
                            f"windows · {payload['successful_windows']} hits"
                        ),
                        active=True,
                        payload=payload,
                    )

                ticker_rows, ticker_summary = analyze_ticker_windows(
                    ticker,
                    prepared_frames[ticker],
                    target_return_pct=target_return_pct,
                    max_window_days=max_window_days,
                    history_years=history_years,
                    frame_is_prepared=True,
                    entry_interpreter=entry_interpreter,
                    entry_strategy=entry_strategy,
                    window_progress_callback=publish_window,
                )
                if not ticker_rows.empty:
                    result_frames.append(ticker_rows)
                summary["tickers_scanned"] = int(summary["tickers_scanned"]) + 1
                if not prepared_frames[ticker].empty:
                    summary["tickers_with_data"] = int(summary["tickers_with_data"]) + 1
                for key, value in ticker_summary.items():
                    summary[key] = int(summary[key]) + int(value)
                completed_tickers += 1
                _set_job_progress(
                    "sliding-window-research",
                    "scanning-windows",
                    pct=5.0 + 90.0 * completed_tickers / total_tickers,
                    label="Sliding-window research",
                    detail=(
                        f"Scanned {completed_tickers} of {total_tickers} tickers · "
                        f"{int(summary['successful_windows'])} hits"
                    ),
                    active=True,
                    payload=progress_payload(
                        summary,
                        phase_pct=100.0 * ticker_in_batch / max(1, len(batch)),
                    ),
                )

        rows = (
            pd.concat(result_frames, ignore_index=True)
            if result_frames
            else pd.DataFrame(
                columns=RESEARCH_COLUMNS
                + (
                    [field[0] for field in entry_interpreter.entry_observation_fields()]
                    if entry_interpreter is not None
                    else []
                )
            )
        )
        hit_days = rows.loc[rows["target_hit"] == 1, "days_to_target"]
        summary["median_days_to_target"] = (
            round(float(hit_days.median()), 2) if not hit_days.empty else 0.0
        )
        summary.update(
            calculate_research_rates(
                int(summary["successful_windows"]), int(summary["failed_windows"])
            )
        )
        _set_job_progress(
            "sliding-window-research",
            "preparing-csv",
            pct=98.0,
            label="Sliding-window research",
            detail="Preparing CSV export...",
            active=True,
            payload=progress_payload(summary, phase_pct=50.0),
        )
        csv_path = _write_sliding_window_research_csv(rows)
        return {
            "summary": summary,
            "rows": _json_safe_value(rows.head(100).to_dict(orient="records")),
            "entry_columns": (
                [
                    {"column": column, "label": label}
                    for column, label, _member, _expression in entry_interpreter.entry_observation_fields()
                ]
                if entry_interpreter is not None
                else []
            ),
            "preview_limit": 100,
            "csv_filename": csv_path.name,
            "download_url": (
                f"/api/research/sliding-window/download?filename={csv_path.name}"
            ),
            "parameters": {
                "scan_scope": _normalize_market_source(scan_scope),
                "entry_strategy": entry_strategy,
                "target_return_pct": target_return_pct,
                "max_window_days": max_window_days,
                "history_years": history_years,
            },
        }
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            close()


@app.get("/api/research/sliding-window")
async def sliding_window_research_view(
    scan_scope: Optional[str] = None,
    ticker_list: Optional[str] = None,
    target_return_pct: float = 25.0,
    max_window_days: int = 30,
    history_years: str = "5",
    entry_strategy: Optional[str] = None,
):
    """Find close-based target windows and export their starting features."""
    if target_return_pct <= 0:
        raise HTTPException(status_code=400, detail="Profit target must be positive")
    if max_window_days < 1:
        raise HTTPException(
            status_code=400,
            detail="Maximum window width must be at least one trading session",
        )
    selected_entry = str(entry_strategy or "").strip() or None
    entry_interpreter = None
    if selected_entry is not None:
        entry_interpreter = _research_entry_interpreter(selected_entry)
    history_text = str(history_years or "5").strip().lower()
    if history_text == "all":
        parsed_history_years = None
    else:
        try:
            parsed_history_years = int(history_text)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Research history must be 1, 3, 5, or all",
            ) from exc
        if parsed_history_years not in {1, 3, 5}:
            raise HTTPException(
                status_code=400,
                detail="Research history must be 1, 3, 5, or all",
            )

    _set_job_progress(
        "sliding-window-research",
        "starting",
        pct=0.0,
        label="Sliding-window research",
        detail="Starting research...",
        active=True,
        payload={"phase_pct": 0.0},
    )
    try:
        execute_kwargs = {
            "scan_scope": scan_scope,
            "ticker_list": ticker_list,
            "target_return_pct": float(target_return_pct),
            "max_window_days": int(max_window_days),
            "history_years": parsed_history_years,
        }
        if selected_entry is not None:
            execute_kwargs["entry_strategy"] = selected_entry
            execute_kwargs["entry_interpreter"] = entry_interpreter
        result = await asyncio.to_thread(
            _execute_sliding_window_research, **execute_kwargs
        )
    except ValueError as exc:
        _set_job_progress(
            "sliding-window-research",
            "failed",
            pct=100.0,
            label="Sliding-window research",
            detail=str(exc),
            active=False,
            error=str(exc),
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Sliding-window research failed: %s", exc, exc_info=True)
        _set_job_progress(
            "sliding-window-research",
            "failed",
            pct=100.0,
            label="Sliding-window research",
            detail=str(exc),
            active=False,
            error=str(exc),
        )
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    summary = result.get("summary", {})
    _set_job_progress(
        "sliding-window-research",
        "done",
        pct=100.0,
        label="Sliding-window research",
        detail=f"Found {int(summary.get('successful_windows', 0))} windows",
        active=False,
        payload={
            **summary,
            "tickers_completed": int(summary.get("tickers_scanned", 0)),
            "total": int(summary.get("tickers_scanned", 0)),
            "phase_pct": 100.0,
        },
    )
    return result


@app.get("/api/research/sliding-window/download")
async def download_sliding_window_research(filename: str):
    """Download one generated research CSV without exposing arbitrary paths."""
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name.startswith("sliding_window_research_"):
        raise HTTPException(status_code=400, detail="Invalid research export name")
    csv_path = _research_exports_dir() / safe_name
    if csv_path.suffix.lower() != ".csv" or not csv_path.is_file():
        raise HTTPException(status_code=404, detail="Research export not found")
    return FileResponse(csv_path, media_type="text/csv", filename=safe_name)


@app.get("/api/research/sliding-window/patterns")
async def sliding_window_research_patterns(
    filename: str,
    feature: str = "ema_20_slope_pct_10",
    x_feature: str = "ema_20_slope_pct_10",
    y_feature: str = "ema_20_reg_r_squared_20",
    bins: int = 10,
    minimum_cell_count: int = 20,
):
    """Return compact full-result aggregates for the research pattern explorer."""
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name.startswith("sliding_window_research_"):
        raise HTTPException(status_code=400, detail="Invalid research export name")
    csv_path = _research_exports_dir() / safe_name
    if csv_path.suffix.lower() != ".csv" or not csv_path.is_file():
        raise HTTPException(status_code=404, detail="Research export not found")
    try:
        frame = await asyncio.to_thread(pd.read_csv, csv_path)
        result = await asyncio.to_thread(
            build_research_pattern_analysis,
            frame,
            feature=feature,
            x_feature=x_feature,
            y_feature=y_feature,
            bins=bins,
            minimum_cell_count=minimum_cell_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _json_safe_value(result)


@app.get("/api/backtest")
async def backtest_view(
    strategy: Optional[str] = None,
    dsl_content: Optional[str] = None,
    limit: int = 25,
    signal_days: Optional[int] = None,
    since_days: Optional[int] = None,
    refresh: bool = False,
    scan_scope: Optional[str] = None,
    exchange: Optional[str] = None,
    ticker_list: Optional[str] = None,
    target_return_pct: Optional[float] = None,
    target_horizon_days: Optional[int] = None,
):
    """Evaluate a saved DSLX strategy and return ranked quality metrics."""
    strategy_name = (strategy or "").strip()
    dsl_text = (dsl_content or "").strip()
    source_type = "editor" if dsl_text else "saved"
    signal_window_days = signal_days if signal_days is not None else since_days
    profile_strategy_name = strategy_name or "Editor Draft"
    structure_profile = _backtest_strategy_profile(
        profile_strategy_name, dsl_text or None
    )

    if not strategy_name and not dsl_text:
        _set_job_progress(
            "backtest",
            "done",
            pct=100.0,
            label="Backtest",
            detail="No strategy selected",
            active=False,
        )
        return {
            "strategy_name": "",
            "source_type": source_type,
            "summary": {
                "count": 0,
                "best_quality": 0.0,
                "avg_return": 0.0,
                "median_return": 0.0,
                "median_max_dd": 0.0,
                "avg_sharpe": 0.0,
            },
            "strategy_profile": structure_profile,
            "strategy_summaries": [],
            "strategy_axis_catalog": BACKTEST_STRATEGY_AXIS_CATALOG,
            "rows": [],
            "chart": {"data": [], "layout": {}},
        }

    strat_path = _dslx_strategy_path(strategy_name) if strategy_name else Path()
    if not dsl_text and not strat_path.exists():
        raise HTTPException(status_code=404, detail="Strategy not found")

    _set_job_progress(
        "backtest",
        "starting",
        pct=0.0,
        label="Backtest",
        detail="Preparing backtest...",
        active=True,
    )

    try:
        if refresh:
            _refresh_market_data_for_gui(
                source=scan_scope or exchange,
                ticker_list=ticker_list,
            )

        evaluate_kwargs = {
            "strategy_path": (strat_path.as_posix() if not dsl_text else None),
            "dsl_content": dsl_text or None,
            "strategy_name": (strategy_name or "Editor Draft"),
        }
        if target_return_pct is not None or target_horizon_days is not None:
            evaluate_kwargs["target_return_pct"] = target_return_pct
            evaluate_kwargs["target_horizon_days"] = target_horizon_days
        if signal_window_days is not None:
            evaluate_kwargs["since_days"] = signal_window_days
        if scan_scope is not None:
            evaluate_kwargs["scan_scope"] = scan_scope
        if exchange is not None:
            evaluate_kwargs["exchange"] = exchange
        if ticker_list is not None:
            evaluate_kwargs["ticker_list"] = ticker_list
        if "progress_callback" in inspect.signature(evaluate_strategies).parameters:
            evaluate_kwargs["progress_callback"] = _update_job_progress
        df = await asyncio.to_thread(evaluate_strategies, **evaluate_kwargs)
    except ValueError as e:
        logger.error("Backtest validation failed for %s: %s", strategy_name, e)
        _set_job_progress(
            "backtest",
            "failed",
            pct=100.0,
            label="Backtest",
            detail=str(e),
            active=False,
            error=str(e),
        )
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(
            "Backtest endpoint failed for %s: %s", strategy_name, e, exc_info=True
        )
        _set_job_progress(
            "backtest",
            "failed",
            pct=100.0,
            label="Backtest",
            detail=str(e),
            active=False,
            error=str(e),
        )
        raise HTTPException(status_code=500, detail=str(e))

    if df.empty:
        csv_path = _write_backtest_results_csv(
            df,
            label=f"backtest_{strategy_name or 'editor_draft'}",
        )
        _set_job_progress(
            "backtest",
            "done",
            pct=100.0,
            label="Backtest",
            detail="No scored results",
            active=False,
        )
        return {
            "strategy_name": profile_strategy_name,
            "source_type": source_type,
            "csv_path": str(csv_path),
            "summary": {
                "count": 0,
                "best_quality": 0.0,
                "avg_return": 0.0,
                "median_return": 0.0,
                "median_max_dd": 0.0,
                "avg_sharpe": 0.0,
            },
            "strategy_profile": structure_profile,
            "strategy_summaries": [
                _backtest_strategy_summary_from_frame(
                    profile_strategy_name,
                    df,
                    index=1,
                    status="done",
                    progress_pct=100.0,
                    detail="No scored rows",
                    structure_profile=structure_profile,
                )
            ],
            "strategy_axis_catalog": BACKTEST_STRATEGY_AXIS_CATALOG,
            "race": _backtest_race_payload(
                [profile_strategy_name],
                [
                    _backtest_strategy_summary_from_frame(
                        profile_strategy_name,
                        df,
                        index=1,
                        status="done",
                        progress_pct=100.0,
                        detail="No scored rows",
                        structure_profile=structure_profile,
                    )
                ],
                active_strategy=profile_strategy_name,
                completed=1,
                total=1,
                pct=100.0,
                phase="done",
                detail="No scored rows",
                ticker_count=0,
                work_completed=0,
                work_total=0,
            ),
            "rows": [],
            "chart": {"data": [], "layout": {}},
        }

    safe_limit = max(1, min(int(limit), 100))
    view = df.head(safe_limit).copy()
    csv_path = _write_backtest_results_csv(
        df,
        label=f"backtest_{strategy_name or 'editor_draft'}",
    )
    rows = []
    for _, row in view.iterrows():
        rows.append(
            {
                "ticker": row["Ticker"],
                "strategy": row["Strategy"],
                "quality_score": round(float(row.get("Quality Score", 0.0)), 2),
                "return_pct": round(float(row.get("Return (%)", 0.0)), 2),
                "win_rate_pct": round(float(row.get("Win Rate (%)", 0.0)), 2),
                "profit_factor": round(float(row.get("Profit Factor", 0.0)), 2),
                "sharpe": round(float(row.get("Sharpe", 0.0)), 2),
                "max_dd_pct": round(float(row.get("Max DD (%)", 0.0)), 2),
                "trades": int(row.get("Trades", 0) or 0),
                "days_since_entry": int(row.get("Days Since Entry", 999) or 999),
                "target_hit_rate_pct": (
                    round(float(row["Target Hit Rate (%)"]), 2)
                    if pd.notna(row.get("Target Hit Rate (%)"))
                    else None
                ),
                "target_entries": int(row.get("Target Entries", 0) or 0),
                "target_hits": int(row.get("Target Hits", 0) or 0),
                "target_speed_score_pct": round(
                    _finite_number(row.get("Target Speed Score (%)")), 2
                ),
                "target_days_to_hit": round(
                    _finite_number(row.get("Target Days To Hit"), 0.0), 2
                ),
                "target_exit_return_pct": round(
                    _finite_number(row.get("Target Exit Return (%)")), 2
                ),
                "target_signal_count": int(
                    _finite_number(row.get("Target Signal Count"), 0.0)
                ),
                "target_unresolved_entries": int(
                    _finite_number(row.get("Target Unresolved Entries"), 0.0)
                ),
            }
        )

    chart_rows = rows[: min(len(rows), 10)]
    chart = {
        "data": [
            {
                "type": "bar",
                "x": [row["ticker"] for row in chart_rows],
                "y": [row["quality_score"] for row in chart_rows],
                "marker": {
                    "color": [row["return_pct"] for row in chart_rows],
                    "colorscale": "RdYlGn",
                    "colorbar": {"title": "Return %"},
                },
                "hovertemplate": "Ticker: %{x}<br>Quality: %{y:.2f}<br>Return: %{marker.color:.2f}%<extra></extra>",
            }
        ],
        "layout": {
            "title": {"text": "Top Quality Scores", "font": {"size": 16}},
            "paper_bgcolor": "#ffffff",
            "plot_bgcolor": "#ffffff",
            "margin": {"l": 50, "r": 20, "t": 40, "b": 60},
            "xaxis": {"title": "Ticker", "tickangle": -25, "automargin": True},
            "yaxis": {"title": "Quality Score"},
        },
    }

    _set_job_progress(
        "backtest",
        "done",
        pct=100.0,
        label="Backtest",
        detail=f"{len(df)} rows scored",
        active=False,
    )

    strategy_summary = _backtest_strategy_summary_from_frame(
        profile_strategy_name,
        df,
        index=1,
        status="done",
        progress_pct=100.0,
        detail=f"{len(df)} rows scored",
        structure_profile=structure_profile,
    )
    target_summary = _target_quality_summary(
        df,
        target_return_pct=target_return_pct,
        target_horizon_days=target_horizon_days,
    )

    return {
        "strategy_name": profile_strategy_name,
        "source_type": source_type,
        "csv_path": str(csv_path),
        "summary": {
            "count": int(len(df)),
            "best_quality": round(float(df["Quality Score"].max()), 2),
            "avg_return": round(
                float(_trade_rows_for_summary(df)["Return (%)"].mean()), 2
            ),
            "median_return": round(
                float(_trade_rows_for_summary(df)["Return (%)"].median()), 2
            ),
            "median_max_dd": round(
                float(_trade_rows_for_summary(df)["Max DD (%)"].median()), 2
            ),
            "avg_sharpe": round(float(_trade_rows_for_summary(df)["Sharpe"].mean()), 2),
            "trades": _trade_count_for_summary(df),
            **target_summary,
        },
        "strategy_profile": structure_profile,
        "strategy_summaries": [strategy_summary],
        "strategy_axis_catalog": BACKTEST_STRATEGY_AXIS_CATALOG,
        "race": _backtest_race_payload(
            [profile_strategy_name],
            [strategy_summary],
            active_strategy=profile_strategy_name,
            completed=1,
            total=1,
            pct=100.0,
            phase="done",
            detail=f"{len(df)} rows scored",
            ticker_count=int(df["Ticker"].nunique()) if not df.empty else 0,
            work_completed=int(df["Ticker"].nunique()) if not df.empty else 0,
            work_total=int(df["Ticker"].nunique()) if not df.empty else 0,
        ),
        "rows": rows,
        "chart": chart,
    }


@app.get("/api/backtest/matrix")
async def backtest_matrix_view(
    strategies: Optional[str] = None,
    all_strategies: bool = False,
    limit: int = 1000,
    signal_days: Optional[int] = None,
    since_days: Optional[int] = None,
    refresh: bool = False,
    scan_scope: Optional[str] = None,
    exchange: Optional[str] = None,
    ticker_list: Optional[str] = None,
    target_return_pct: Optional[float] = None,
    target_horizon_days: Optional[int] = None,
):
    """Evaluate multiple saved strategies and return rows for flexible 2D plotting."""
    requested = _parse_strategy_selection(strategies)
    available = get_strategies()
    if all_strategies or any(item.lower() == "all" for item in requested):
        strategy_names = available
    else:
        strategy_names = requested

    strategy_names = list(dict.fromkeys(strategy_names))
    if not strategy_names:
        return {
            "source_type": "saved_matrix",
            "strategies": [],
            "metrics": BACKTEST_METRICS,
            "strategy_axis_catalog": BACKTEST_STRATEGY_AXIS_CATALOG,
            "summary": {
                "count": 0,
                "strategy_count": 0,
                "ticker_count": 0,
                "best_quality": 0.0,
                "avg_return": 0.0,
                "median_return": 0.0,
                "median_max_dd": 0.0,
                "avg_sharpe": 0.0,
            },
            "rows": [],
        }

    missing = [
        name for name in strategy_names if not _dslx_strategy_path(name).exists()
    ]
    if missing:
        raise HTTPException(
            status_code=404,
            detail=f"Strategy not found: {', '.join(missing[:5])}",
        )

    signal_window_days = signal_days if signal_days is not None else since_days
    frames: list[pd.DataFrame] = []
    total_strategies = len(strategy_names)
    db = get_db()
    latest_market_date = db.get_latest_market_date()
    ticker_universe = filter_tickers_by_exchange_and_list(
        list(_cached_backtest_universe(_db_path_for(db), latest_market_date)),
        exchange=exchange,
        ticker_list=ticker_list,
        scan_scope=scan_scope,
    )
    if _normalize_market_source(scan_scope or exchange or "xetra") == "nasdaq":
        nasdaq_catalogue = set(_load_metadata_file_map(NASDAQ_METADATA_PATH))
        ticker_universe = [
            ticker for ticker in ticker_universe if ticker in nasdaq_catalogue
        ]
    estimated_ticker_count = len(ticker_universe)
    total_work_items = total_strategies * estimated_ticker_count
    strategy_concurrency, ticker_workers = _backtest_matrix_worker_plan(
        total_strategies
    )
    logger.info(
        "Backtest matrix worker plan: strategies=%d strategy_concurrency=%d ticker_workers=%d estimated_tickers=%d",
        total_strategies,
        strategy_concurrency,
        ticker_workers,
        estimated_ticker_count,
    )
    strategy_worker_semaphore = asyncio.Semaphore(strategy_concurrency)
    run_id = _new_backtest_race_run(strategy_names)
    strategy_profiles = {
        name: _backtest_strategy_profile(name) for name in strategy_names
    }
    _append_backtest_race_event(
        run_id,
        "run_started",
        payload={
            "strategies": list(strategy_names),
            "strategy_count": total_strategies,
            "ticker_count": estimated_ticker_count,
            "work_total": total_work_items,
            "work_completed": 0,
            "scan_scope": scan_scope or "",
            "exchange": exchange or "",
            "ticker_list_count": len(_parse_strategy_selection(ticker_list)),
        },
        active=True,
    )
    strategy_summaries = [
        {
            "strategy": name,
            "index": idx,
            "status": "queued",
            "progress_pct": 0.0,
            "detail": "Queued",
            "count": 0,
            "ticker_count": estimated_ticker_count,
            "processed_tickers": 0,
            "scored_tickers": 0,
            "no_trade_tickers": 0,
            "error_tickers": 0,
            "completed_tickers": 0,
            "total_tickers": estimated_ticker_count,
            "last_ticker": "",
            "best_ticker": "",
            "best_return_pct": 0.0,
            "quality_score": 0.0,
            "avg_quality_score": 0.0,
            "return_pct": 0.0,
            "sharpe": 0.0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
            "max_dd_pct": 0.0,
            "speed_score": 0.0,
            "structure_score": round(
                _finite_number(strategy_profiles[name].get("structure_score"), 0.0), 2
            ),
            "structure_axes": dict(strategy_profiles[name].get("structure_axes", {})),
            "structure_tags": list(strategy_profiles[name].get("structure_tags", [])),
            "axis_order": list(strategy_profiles[name].get("axis_order", [])),
        }
        for idx, name in enumerate(strategy_names, start=1)
    ]
    live_strategy_stats = [_empty_backtest_live_stats() for _ in strategy_names]

    def _publish_race_state(
        *,
        active_strategy: str | None,
        current_index: int,
        current_pct: float,
        phase: str,
        detail: str,
        active: bool = True,
        error: str | None = None,
    ) -> None:
        completed_total = sum(
            1
            for lane in strategy_summaries
            if str(lane.get("status")) in {"done", "failed"}
        )
        all_done = completed_total >= total_strategies
        any_failed = any(
            str(lane.get("status")) == "failed" for lane in strategy_summaries
        )
        lane_progress_sum = sum(
            max(0.0, min(100.0, _finite_number(lane.get("progress_pct"), 0.0)))
            for lane in strategy_summaries
        )
        known_work_total = sum(
            max(0, int(_finite_number(lane.get("total_tickers"), 0.0)))
            for lane in strategy_summaries
        )
        if known_work_total <= 0:
            known_work_total = total_work_items
        completed_work_items = 0
        for lane in strategy_summaries:
            lane_total = max(0, int(_finite_number(lane.get("total_tickers"), 0.0)))
            lane_completed = max(
                0, int(_finite_number(lane.get("completed_tickers"), 0.0))
            )
            if str(lane.get("status")) in {"done", "failed"} and lane_total > 0:
                lane_completed = lane_total
            completed_work_items += min(lane_completed, lane_total or lane_completed)
        if not all_done and 0 <= current_index < len(strategy_summaries):
            current_lane_pct = max(0.0, min(100.0, float(current_pct)))
            existing_lane_pct = max(
                0.0,
                min(
                    100.0,
                    _finite_number(
                        strategy_summaries[current_index].get("progress_pct"), 0.0
                    ),
                ),
            )
            lane_progress_sum += max(0.0, current_lane_pct - existing_lane_pct)
            lane_total = max(
                0,
                int(
                    _finite_number(
                        strategy_summaries[current_index].get("total_tickers"),
                        float(estimated_ticker_count),
                    )
                ),
            )
            existing_completed = max(
                0,
                int(
                    _finite_number(
                        strategy_summaries[current_index].get("completed_tickers"), 0.0
                    )
                ),
            )
            current_completed = int(
                round((current_lane_pct / 100.0) * max(1, lane_total))
            )
            completed_work_items += max(0, current_completed - existing_completed)
        overall_pct = (
            (completed_work_items / max(1, known_work_total)) * 100.0
            if known_work_total > 0
            else lane_progress_sum / max(1, total_strategies)
        )
        if all_done:
            job_phase = "failed" if any_failed or phase == "failed" else "done"
        elif phase == "failed" and total_strategies <= 1:
            job_phase = "failed"
        else:
            job_phase = "running"
        job_active = (active or not all_done) and job_phase not in {"done", "failed"}
        display_work_total = known_work_total or total_work_items
        work_detail = (
            f"{completed_work_items}/{display_work_total} ticker-strategy checks"
            if display_work_total > 0
            else detail
        )
        race_payload = _backtest_race_payload(
            strategy_names,
            strategy_summaries,
            run_id=run_id,
            active_strategy=active_strategy,
            completed=completed_total,
            total=total_strategies,
            pct=overall_pct,
            phase=job_phase,
            detail=work_detail if job_phase == "running" else detail,
            work_completed=completed_work_items,
            work_total=display_work_total,
            ticker_count=estimated_ticker_count,
        )
        _set_job_progress(
            "backtest",
            job_phase,
            pct=overall_pct,
            label="Backtest Matrix",
            detail=work_detail if job_phase == "running" else detail,
            active=job_active,
            error=error,
            payload={"backtest_race": race_payload},
        )

    _publish_race_state(
        active_strategy=None,
        current_index=0,
        current_pct=0.0,
        phase="starting",
        detail=f"Preparing {total_strategies} strategies...",
        active=True,
    )

    try:
        if refresh:
            _refresh_market_data_for_gui(
                source=scan_scope or exchange,
                ticker_list=ticker_list,
            )
        strategy_state_lock = Lock()

        async def _run_strategy_worker(index: int, strategy_name: str):
            async with strategy_worker_semaphore:
                current_index = index - 1
                start_detail = f"{strategy_name} ({index}/{total_strategies})"
                loaded_from_eval_cache = False
                _append_backtest_race_event(
                    run_id,
                    "lane_started",
                    lane=strategy_name,
                    payload={
                        "strategy": strategy_name,
                        "index": index,
                        "work_items": "ticker_universe",
                    },
                    active=True,
                )
                with strategy_state_lock:
                    strategy_summaries[current_index].update(
                        {
                            "status": "running",
                            "progress_pct": 0.0,
                            "detail": start_detail,
                        }
                    )
                _publish_race_state(
                    active_strategy=strategy_name,
                    current_index=current_index,
                    current_pct=0.0,
                    phase="running",
                    detail=start_detail,
                    active=True,
                )

                def _strategy_progress_callback(
                    state: dict[str, object],
                    *,
                    _index=current_index,
                    _strategy_name=strategy_name,
                ) -> None:
                    if not isinstance(state, dict):
                        return
                    phase = str(state.get("phase") or "running")
                    active = bool(state.get("active", True))
                    detail = (
                        str(state.get("detail") or "").strip()
                        or f"{_strategy_name} running"
                    )
                    pct_value = _safe_float(state.get("pct"), 0.0) or 0.0
                    payload = state.get("payload")
                    ticker_result = (
                        payload.get("ticker_result")
                        if isinstance(payload, dict)
                        else None
                    )
                    nonlocal loaded_from_eval_cache
                    if (
                        phase == "done"
                        and not active
                        and not isinstance(ticker_result, dict)
                    ):
                        loaded_from_eval_cache = True
                    with strategy_state_lock:
                        if isinstance(payload, dict):
                            _apply_backtest_live_ticker_result(
                                strategy_summaries[_index],
                                live_strategy_stats[_index],
                                ticker_result,
                            )
                        strategy_summaries[_index]["status"] = (
                            "done" if phase == "done" or not active else "running"
                        )
                        strategy_summaries[_index]["progress_pct"] = round(
                            max(0.0, min(100.0, float(pct_value))), 2
                        )
                        completed_tickers = int(
                            strategy_summaries[_index].get("completed_tickers") or 0
                        )
                        total_tickers = int(
                            strategy_summaries[_index].get("total_tickers") or 0
                        )
                        last_ticker = str(
                            strategy_summaries[_index].get("last_ticker") or ""
                        )
                        if last_ticker and total_tickers:
                            strategy_summaries[_index][
                                "detail"
                            ] = f"{completed_tickers}/{total_tickers} tickers, last {last_ticker}"
                        else:
                            strategy_summaries[_index]["detail"] = detail
                        lane_snapshot = dict(strategy_summaries[_index])
                    if isinstance(ticker_result, dict):
                        ticker = str(ticker_result.get("ticker") or "").strip()
                        trades = _finite_number(ticker_result.get("trades"), 0.0)
                        event_payload = {
                            **ticker_result,
                            "strategy": _strategy_name,
                            "progress_pct": round(
                                max(0.0, min(100.0, float(pct_value))), 2
                            ),
                            "scored": not bool(ticker_result.get("error"))
                            and float(trades) > 0,
                            "no_trade": not bool(ticker_result.get("error"))
                            and float(trades) <= 0,
                            "cache_hit": False,
                            "work_key": _work_item_key(
                                run_id=run_id,
                                strategy_name=_strategy_name,
                                ticker=ticker,
                                params={
                                    "signal_days": signal_window_days,
                                    "scan_scope": scan_scope,
                                    "exchange": exchange,
                                },
                            ),
                            "lane": lane_snapshot,
                        }
                        _append_backtest_race_event(
                            run_id,
                            "ticker_done",
                            lane=_strategy_name,
                            payload=event_payload,
                            active=True,
                        )
                    elif phase == "done" and not active:
                        _append_backtest_race_event(
                            run_id,
                            "lane_cached",
                            lane=_strategy_name,
                            payload={
                                "strategy": _strategy_name,
                                "detail": detail,
                                "progress_pct": round(
                                    max(0.0, min(100.0, float(pct_value))), 2
                                ),
                                "cache_hit": True,
                                "work_key": _work_item_key(
                                    run_id=run_id,
                                    strategy_name=_strategy_name,
                                    params={
                                        "signal_days": signal_window_days,
                                        "scan_scope": scan_scope,
                                        "exchange": exchange,
                                    },
                                ),
                            },
                            active=True,
                        )
                    _publish_race_state(
                        active_strategy=_strategy_name,
                        current_index=_index,
                        current_pct=float(pct_value),
                        phase=phase,
                        detail=str(strategy_summaries[_index].get("detail") or detail),
                        active=active,
                    )

                strat_path = _dslx_strategy_path(strategy_name)
                evaluate_kwargs = {
                    "strategy_path": strat_path.as_posix(),
                    "strategy_name": strategy_name,
                    "dsl_content": None,
                    "progress_callback": _strategy_progress_callback,
                    "since_days": signal_window_days,
                    "scan_scope": scan_scope,
                    "exchange": exchange,
                    "ticker_list": ticker_list,
                    "max_workers": ticker_workers,
                    "target_return_pct": target_return_pct,
                    "target_horizon_days": target_horizon_days,
                }
                try:
                    df = await asyncio.to_thread(
                        _evaluate_strategy_frame, **evaluate_kwargs
                    )
                except Exception as exc:
                    logger.error(
                        "Backtest worker failed for %s: %s",
                        strategy_name,
                        exc,
                        exc_info=True,
                    )
                    with strategy_state_lock:
                        strategy_summaries[current_index].update(
                            {
                                "status": "failed",
                                "detail": str(exc),
                                "progress_pct": 100.0,
                            }
                        )
                    _publish_race_state(
                        active_strategy=strategy_name,
                        current_index=current_index,
                        current_pct=100.0,
                        phase="failed",
                        detail=str(exc),
                        active=False,
                        error=str(exc),
                    )
                    return current_index, pd.DataFrame(), exc

                if loaded_from_eval_cache and not df.empty:
                    total_cached_rows = int(len(df))
                    for completed, (_, row) in enumerate(df.iterrows(), start=1):
                        ticker_result = _backtest_ticker_result_from_series(
                            row,
                            completed=completed,
                            total=total_cached_rows,
                        )
                        pct_value = 5.0 + (
                            (completed / max(1, total_cached_rows)) * 88.0
                        )
                        with strategy_state_lock:
                            _apply_backtest_live_ticker_result(
                                strategy_summaries[current_index],
                                live_strategy_stats[current_index],
                                ticker_result,
                            )
                            strategy_summaries[current_index]["status"] = "running"
                            strategy_summaries[current_index]["progress_pct"] = round(
                                max(0.0, min(100.0, float(pct_value))), 2
                            )
                            strategy_summaries[current_index][
                                "detail"
                            ] = f"{completed}/{total_cached_rows} cached rows, last {ticker_result['ticker']}"
                            lane_snapshot = dict(strategy_summaries[current_index])
                        _append_backtest_race_event(
                            run_id,
                            "ticker_done",
                            lane=strategy_name,
                            payload={
                                **ticker_result,
                                "strategy": strategy_name,
                                "progress_pct": round(
                                    max(0.0, min(100.0, float(pct_value))), 2
                                ),
                                "scored": not bool(ticker_result.get("error"))
                                and _finite_number(ticker_result.get("trades"), 0.0)
                                > 0,
                                "no_trade": not bool(ticker_result.get("error"))
                                and _finite_number(ticker_result.get("trades"), 0.0)
                                <= 0,
                                "cache_hit": True,
                                "work_key": _work_item_key(
                                    run_id=run_id,
                                    strategy_name=strategy_name,
                                    ticker=ticker_result.get("ticker"),
                                    params={
                                        "signal_days": signal_window_days,
                                        "scan_scope": scan_scope,
                                        "exchange": exchange,
                                    },
                                ),
                                "lane": lane_snapshot,
                            },
                            active=True,
                        )
                        _publish_race_state(
                            active_strategy=strategy_name,
                            current_index=current_index,
                            current_pct=float(pct_value),
                            phase="running",
                            detail=strategy_summaries[current_index]["detail"],
                            active=True,
                        )

                strategy_summary = _backtest_strategy_summary_from_frame(
                    strategy_name,
                    df,
                    index=index,
                    status="done",
                    progress_pct=100.0,
                    detail=(
                        f"{len(df)} rows scored" if not df.empty else "No scored rows"
                    ),
                    structure_profile=strategy_profiles.get(strategy_name),
                )
                with strategy_state_lock:
                    completed_tickers = int(
                        strategy_summaries[current_index].get("completed_tickers") or 0
                    )
                    processed_tickers = int(
                        strategy_summaries[current_index].get("processed_tickers") or 0
                    )
                    scored_tickers = int(
                        strategy_summaries[current_index].get("scored_tickers") or 0
                    )
                    no_trade_tickers = int(
                        strategy_summaries[current_index].get("no_trade_tickers") or 0
                    )
                    error_tickers = int(
                        strategy_summaries[current_index].get("error_tickers") or 0
                    )
                    total_tickers = int(
                        strategy_summaries[current_index].get("total_tickers") or 0
                    )
                    best_ticker = str(
                        strategy_summaries[current_index].get("best_ticker") or ""
                    )
                    best_return_pct = _finite_number(
                        strategy_summaries[current_index].get("best_return_pct"), 0.0
                    )
                    strategy_summaries[current_index].update(strategy_summary)
                    if completed_tickers <= 0:
                        completed_tickers = int(
                            strategy_summary.get("completed_tickers") or 0
                        )
                    if processed_tickers <= 0:
                        processed_tickers = int(
                            strategy_summary.get("processed_tickers")
                            or completed_tickers
                        )
                    if scored_tickers <= 0:
                        scored_tickers = int(
                            strategy_summary.get("scored_tickers") or 0
                        )
                    if no_trade_tickers <= 0:
                        no_trade_tickers = int(
                            strategy_summary.get("no_trade_tickers") or 0
                        )
                    if error_tickers <= 0:
                        error_tickers = int(strategy_summary.get("error_tickers") or 0)
                    if total_tickers <= 0:
                        total_tickers = int(strategy_summary.get("total_tickers") or 0)
                    if not best_ticker:
                        best_ticker = str(strategy_summary.get("best_ticker") or "")
                    if best_return_pct == 0.0:
                        best_return_pct = _finite_number(
                            strategy_summary.get("best_return_pct"), 0.0
                        )
                    strategy_summaries[current_index][
                        "completed_tickers"
                    ] = completed_tickers
                    strategy_summaries[current_index][
                        "processed_tickers"
                    ] = processed_tickers
                    strategy_summaries[current_index]["scored_tickers"] = scored_tickers
                    strategy_summaries[current_index][
                        "no_trade_tickers"
                    ] = no_trade_tickers
                    strategy_summaries[current_index]["error_tickers"] = error_tickers
                    strategy_summaries[current_index]["total_tickers"] = total_tickers
                    strategy_summaries[current_index]["best_ticker"] = best_ticker
                    strategy_summaries[current_index]["best_return_pct"] = round(
                        best_return_pct, 2
                    )
                    strategy_summaries[current_index]["status"] = "done"
                    strategy_summaries[current_index]["progress_pct"] = 100.0
                    strategy_summaries[current_index]["detail"] = (
                        f"{len(df)} rows scored" if not df.empty else "No scored rows"
                    )
                _publish_race_state(
                    active_strategy=strategy_name,
                    current_index=current_index,
                    current_pct=100.0,
                    phase="done",
                    detail=strategy_summaries[current_index]["detail"],
                    active=False,
                )
                _append_backtest_race_event(
                    run_id,
                    "lane_done",
                    lane=strategy_name,
                    payload={
                        "strategy": strategy_name,
                        "index": index,
                        "rows_scored": int(len(df)),
                        "ticker_count": int(
                            strategy_summaries[current_index].get("total_tickers") or 0
                        ),
                        "completed_tickers": int(
                            strategy_summaries[current_index].get("completed_tickers")
                            or 0
                        ),
                        "processed_tickers": int(
                            strategy_summaries[current_index].get("processed_tickers")
                            or 0
                        ),
                        "scored_tickers": int(
                            strategy_summaries[current_index].get("scored_tickers") or 0
                        ),
                        "no_trade_tickers": int(
                            strategy_summaries[current_index].get("no_trade_tickers")
                            or 0
                        ),
                        "error_tickers": int(
                            strategy_summaries[current_index].get("error_tickers") or 0
                        ),
                        "lane": dict(strategy_summaries[current_index]),
                    },
                    active=True,
                )
                return current_index, df, None

        tasks = [
            asyncio.create_task(_run_strategy_worker(index, strategy_name))
            for index, strategy_name in enumerate(strategy_names, start=1)
        ]
        results = await asyncio.gather(*tasks)
        first_error: Exception | None = None
        first_error_status = 500
        for _, df, err in results:
            if err is not None:
                if first_error is None:
                    first_error = err
                    first_error_status = 400 if isinstance(err, ValueError) else 500
                continue
            if not df.empty:
                frames.append(df)
        if first_error is not None:
            raise HTTPException(status_code=first_error_status, detail=str(first_error))
    except HTTPException:
        raise
    except ValueError as e:
        logger.error("Backtest matrix validation failed: %s", e)
        _set_job_progress(
            "backtest",
            "failed",
            pct=100.0,
            label="Backtest Matrix",
            detail=str(e),
            active=False,
            error=str(e),
        )
        _publish_race_state(
            active_strategy=None,
            current_index=max(0, total_strategies - 1),
            current_pct=100.0,
            phase="failed",
            detail=str(e),
            active=False,
            error=str(e),
        )
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Backtest matrix endpoint failed: %s", e, exc_info=True)
        _set_job_progress(
            "backtest",
            "failed",
            pct=100.0,
            label="Backtest Matrix",
            detail=str(e),
            active=False,
            error=str(e),
        )
        _publish_race_state(
            active_strategy=None,
            current_index=max(0, total_strategies - 1),
            current_pct=100.0,
            phase="failed",
            detail=str(e),
            active=False,
            error=str(e),
        )
        raise HTTPException(status_code=500, detail=str(e))

    if frames:
        df = pd.concat(frames, ignore_index=True)
        if "Quality Score" in df.columns:
            df = df.sort_values(by="Quality Score", ascending=False)
    else:
        df = pd.DataFrame()

    safe_limit = max(1, min(int(limit), 5000))
    view = df.head(safe_limit).copy() if not df.empty else df
    rows = [_backtest_row_from_series(row) for _, row in view.iterrows()]
    target_summary = _target_quality_summary(
        df,
        target_return_pct=target_return_pct,
        target_horizon_days=target_horizon_days,
    )
    csv_label = (
        "backtest_matrix_"
        + "_".join(strategy_names[:3])
        + (f"_plus_{len(strategy_names) - 3}" if len(strategy_names) > 3 else "")
    )
    csv_path = _write_backtest_results_csv(df, label=csv_label)

    _set_job_progress(
        "backtest",
        "done",
        pct=100.0,
        label="Backtest Matrix",
        detail=f"{len(df)} rows scored",
        active=False,
        payload={
            "backtest_race": _backtest_race_payload(
                strategy_names,
                strategy_summaries,
                run_id=run_id,
                active_strategy=strategy_names[-1] if strategy_names else None,
                completed=total_strategies,
                total=total_strategies,
                pct=100.0,
                phase="done",
                detail=f"{len(df)} rows scored",
            )
        },
    )
    _append_backtest_race_event(
        run_id,
        "run_done",
        payload={
            "rows_scored": int(len(df)),
            "strategy_count": int(len(strategy_names)),
            "ticker_count": int(df["Ticker"].nunique()) if not df.empty else 0,
        },
        active=False,
    )

    return {
        "source_type": "saved_matrix",
        "run_id": run_id,
        "csv_path": str(csv_path),
        "strategies": strategy_names,
        "strategy_summaries": strategy_summaries,
        "strategy_axis_catalog": BACKTEST_STRATEGY_AXIS_CATALOG,
        "race": _backtest_race_payload(
            strategy_names,
            strategy_summaries,
            run_id=run_id,
            active_strategy=strategy_names[-1] if strategy_names else None,
            completed=total_strategies,
            total=total_strategies,
            pct=100.0,
            phase="done",
            detail=f"{len(df)} rows scored",
        ),
        "metrics": BACKTEST_METRICS,
        "universe": {
            "scan_scope": scan_scope or "",
            "exchange": exchange or "",
            "ticker_list_count": len(_parse_strategy_selection(ticker_list)),
        },
        "summary": {
            "count": int(len(df)),
            "returned": int(len(rows)),
            "strategy_count": int(len(strategy_names)),
            "ticker_count": int(df["Ticker"].nunique()) if not df.empty else 0,
            "best_quality": round(
                _finite_number(df["Quality Score"].max() if not df.empty else 0.0), 2
            ),
            "avg_return": round(
                _finite_number(
                    _trade_rows_for_summary(df)["Return (%)"].mean()
                    if not df.empty
                    else 0.0
                ),
                2,
            ),
            "median_return": round(
                _finite_number(
                    _trade_rows_for_summary(df)["Return (%)"].median()
                    if not df.empty
                    else 0.0
                ),
                2,
            ),
            "median_max_dd": round(
                _finite_number(
                    _trade_rows_for_summary(df)["Max DD (%)"].median()
                    if not df.empty
                    else 0.0
                ),
                2,
            ),
            "avg_sharpe": round(
                _finite_number(
                    _trade_rows_for_summary(df)["Sharpe"].mean()
                    if not df.empty
                    else 0.0
                ),
                2,
            ),
            **target_summary,
            "trades": _trade_count_for_summary(df),
        },
        "rows": rows,
    }


@app.get("/api/chart/{ticker}")
async def get_chart(
    ticker: str,
    days: int = 90,
    strategy: Optional[str] = None,
    dsl_content: Optional[str] = None,
    macd_fast: int = 12,
    macd_slow: int = 26,
    macd_signal: int = 9,
    rsi_period: int = 14,
    stoch_rsi_period: int = 14,
    stoch_rsi_k: int = 3,
    stoch_rsi_d: int = 3,
    supertrend_period: int = 10,
    supertrend_multiplier: float = 3.0,
    candle_mode: str = "heikin_ashi",
    rsi_trigger: float = 50.0,
    stoch_trigger: float = 20.0,
    ema_relationship_enabled: bool = False,
    ema_relationship_fast: int = 10,
    ema_relationship_slow: int = 20,
    supertrend_event_enabled: bool = False,
    ema_slope_period_1: int = 20,
    ema_slope_period_2: int = 50,
    ema_slope_period_3: int = 200,
    ema_overlay_periods: str | None = None,
    ema_overlay_specs: str | None = None,
):
    """Generate and return an interactive chart for a ticker. Fetches if missing."""
    db = get_db()
    ticker = ticker.upper()
    blacklist = _cached_blacklist_tickers()
    is_blacklisted = ticker in blacklist

    # 1. Try to get data from database
    conn = db._get_connection()
    safe_days = max(1, min(days, 3650))
    # Load a warm-up window for long indicators (especially EMA 200), then
    # constrain the displayed x-axis back to the requested chart window.
    indicator_warmup_days = max(safe_days, 420)
    query = f"SELECT * FROM etf_data WHERE ticker = ? ORDER BY date DESC LIMIT {indicator_warmup_days}"
    df = pd.read_sql_query(query, conn, params=(ticker,))

    latest_cached_day = None
    if not df.empty:
        latest_col = "date" if "date" in df.columns else "Date"
        try:
            latest_cached_day = pd.to_datetime(df[latest_col].max()).date()
        except Exception:
            latest_cached_day = None

    # 2. If data is missing, too sparse, or genuinely stale, fetch it.
    # Keep at least 100 bars so indicator warmup stays reliable for EMA50 and ATR.
    if not is_blacklisted and (
        df.empty
        or len(df) < 100
        or _is_stale_date(
            latest_cached_day,
            threshold_days=CHART_CACHE_STALE_AFTER_DAYS,
        )
    ):
        logger.info(
            "Cache refresh for %s (count=%d, latest=%s). Fetching from Yahoo Finance...",
            ticker,
            len(df),
            latest_cached_day,
        )
        try:
            refresher = MarketDataRefresher(db_path=str(db.db_path))
            processed_df = refresher.refresh_ticker_data(
                ticker=ticker,
                depth=indicator_warmup_days,
                min_existing_rows=max(100, min(indicator_warmup_days, 420)),
            )

            has_st = (
                not processed_df["Supertrend"].isna().all()
                if "Supertrend" in processed_df.columns
                else False
            )
            logger.info(
                "Ticker refresh complete for %s. Rows=%d, Supertrend calculated=%s",
                ticker,
                len(processed_df),
                has_st,
            )

            df = processed_df.sort_values("Date").tail(indicator_warmup_days)
        except Exception as e:
            logger.warning("Failed to fetch %s on demand: %s", ticker, e)
            # Instead of crashing let's return a specific error that the UI can catch
            raise HTTPException(
                status_code=404, detail=f"Data fetch failed for {ticker}: {str(e)}"
            )
    elif is_blacklisted and df.empty:
        raise HTTPException(
            status_code=404,
            detail=f"Ticker {ticker} is blacklisted and has no cached data",
        )

    if df.empty:
        raise HTTPException(
            status_code=404, detail=f"No data found for ticker {ticker}"
        )

    df = df.sort_values("date" if "date" in df.columns else "Date")
    # Match the plotter's expected column names (normalized)
    rename_cols = {
        "date": "Date",
        "open": "Open",
        "high": "High",
        "low": "Low",
        "close": "Close",
        "volume": "Volume",
        "ema_50": "EMA_50",
        "supertrend": "Supertrend",
        "st_upper": "ST_Upper",
        "st_lower": "ST_Lower",
        "signal": "Signal",
    }
    # Direct rename to ensure uppercase matching for plotter
    df = df.rename(columns=rename_cols)

    # Check if we have the critical columns after normalization
    required = ["Date", "Close", "Open", "High", "Low"]
    missing = [c for c in required if c not in df.columns]

    if missing:
        logger.warning(
            "Normalizing column names from DB for %s. Missing: %s. Available: %s",
            ticker,
            missing,
            df.columns.tolist(),
        )
        # Check if we have 'open_price' instead of 'open' (some legacy code used 'open_price')
        if "open_price" in df.columns and "Open" not in df.columns:
            df = df.rename(columns={"open_price": "Open"})
            missing = [c for c in required if c not in df.columns]

    if missing:
        # If still missing, we might have a data integrity issue
        logger.error(
            "CRITICAL: %s is missing required columns %s for plotting.", ticker, missing
        )
        raise HTTPException(
            status_code=500,
            detail=f"Database schema mismatch for {ticker}. Missing {missing}",
        )

    strategy_content = ""
    if dsl_content:
        strategy_content = dsl_content
    elif strategy:
        strategy_content = load_strategy_content(strategy)

    if strategy_content:
        is_structural_dslx = bool(
            re.match(r"^\s*(?:universe|strategy)\b", strategy_content, re.IGNORECASE)
        )
        if is_structural_dslx:
            try:
                # Structural DSLX is not a legacy entry expression. Evaluate it
                # with the DSLX interpreter so charts receive genuine historical
                # entry/exit masks without noisy legacy-parser errors.
                df = dslx_backtest_signals(
                    strategy_content,
                    df.copy(),
                    ticker=ticker,
                )
            except DSLXError:
                logger.debug(
                    "Could not enrich chart data with structural DSLX for %s",
                    ticker,
                    exc_info=True,
                )
        else:
            entry_script, exit_script = parse_strategy_scripts(strategy_content)
            if entry_script:
                bt = Backtester()
                try:
                    strat_res = bt.scripted_strategy(
                        df.copy(),
                        ticker=ticker,
                        entry_script=entry_script,
                        exit_script=exit_script,
                    )
                    if (
                        isinstance(strat_res, dict)
                        and strat_res.get("df") is not None
                        and not strat_res["df"].empty
                    ):
                        df = strat_res["df"]
                except Exception:
                    logger.debug(
                        "Could not enrich chart data with strategy indicators for %s",
                        ticker,
                    )

    overlay_periods = [ema_slope_period_1, ema_slope_period_2, ema_slope_period_3]
    if ema_overlay_periods:
        try:
            parsed_overlay_periods = json.loads(ema_overlay_periods)
            if isinstance(parsed_overlay_periods, list):
                overlay_periods = parsed_overlay_periods
        except (TypeError, ValueError, json.JSONDecodeError):
            logger.warning("Ignoring malformed ema_overlay_periods query parameter")
    overlay_periods = list(
        dict.fromkeys(
            int(period)
            for period in overlay_periods
            if str(period).strip().isdigit() and 2 <= int(period) <= 500
        )
    )
    overlay_specs = None
    if ema_overlay_specs:
        try:
            parsed_overlay_specs = json.loads(ema_overlay_specs)
            if isinstance(parsed_overlay_specs, list):
                overlay_specs = parsed_overlay_specs
        except (TypeError, ValueError, json.JSONDecodeError):
            logger.warning("Ignoring malformed ema_overlay_specs query parameter")

    # Keep source-aware EMA overlays in sync with the strategy.  Both DSLX
    # (``candle.ema("low", 20)``) and legacy DSL (``ema_low(20)``) are in
    # active use; previously only DSLX replaced the generic control-panel
    # EMA overlays, causing a legacy High/Low pair to be rendered as one
    # close-based curve instead.
    source_ema_matches = list(
        re.findall(
            r"\bema_(open|high|low|close)\s*\(\s*(\d+)\s*\)",
            strategy_content,
            re.IGNORECASE,
        )
    )
    for arguments in re.findall(
        r"\b(?:candle\.)?ema\s*\(([^)]*)\)",
        strategy_content,
        re.IGNORECASE,
    ):
        source_ema_matches.extend(
            re.findall(
                r"[\"'](open|high|low|close)[\"']\s*,\s*(\d+)",
                arguments,
                re.IGNORECASE,
            )
        )
    strategy_ema_specs = [
        {"source": source.lower(), "period": int(period)}
        for source, period in source_ema_matches
        if 2 <= int(period) <= 500
    ]
    if strategy_ema_specs:
        overlay_specs = list(
            {
                (item["period"], item["source"]): item for item in strategy_ema_specs
            }.values()
        )
        overlay_periods = sorted({int(item["period"]) for item in overlay_specs})

    def _atr_stop_trace(frame: pd.DataFrame) -> dict:
        """Return a long-position stop guide at close minus two ATRs."""
        local_df = frame.copy()
        dates = pd.to_datetime(local_df["Date"], errors="coerce")
        high = pd.to_numeric(local_df["High"], errors="coerce")
        low = pd.to_numeric(local_df["Low"], errors="coerce")
        close = pd.to_numeric(local_df["Close"], errors="coerce")
        previous_close = close.shift(1)
        true_range = pd.concat(
            [high - low, (high - previous_close).abs(), (low - previous_close).abs()],
            axis=1,
        ).max(axis=1)
        atr = true_range.rolling(window=14, min_periods=14).mean()
        stop = close - (2.0 * atr)
        return {
            "type": "scatter",
            "mode": "lines",
            "name": "Stop Loss (Close - 2×ATR)",
            "x": [value.isoformat() if pd.notna(value) else None for value in dates],
            "y": [float(value) if pd.notna(value) else None for value in stop],
            "line": {"color": "#dc2626", "width": 2, "dash": "dash"},
            "connectgaps": False,
            "hovertemplate": "Stop: %{y:.2f}<extra>2× ATR stop</extra>",
        }

    def _fallback_plot_payload(frame: pd.DataFrame) -> dict:
        """Build a minimal chart payload when Plotly is unavailable."""
        local_df = frame.copy()
        local_df["Date"] = pd.to_datetime(local_df["Date"], errors="coerce")
        dates = [d.isoformat() if pd.notna(d) else None for d in local_df["Date"]]
        close = (
            pd.to_numeric(local_df.get("Close"), errors="coerce").fillna(0.0).tolist()
        )
        data = [
            {
                "type": "scatter",
                "mode": "lines",
                "name": "Close",
                "x": dates,
                "y": close,
            }
        ]
        data.append(_atr_stop_trace(local_df))

        for candidate in ("Supertrend", "supertrend", "st", "ST_Lower", "st_lower"):
            if candidate in local_df.columns:
                series = pd.to_numeric(local_df[candidate], errors="coerce")
                series = series.ffill().bfill().fillna(0.0)
                data.append(
                    {
                        "type": "scatter",
                        "mode": "lines",
                        "name": "ST",
                        "x": dates,
                        "y": series.tolist(),
                        "line": {"color": "#10b981", "width": 2},
                    }
                )
                break

        return {
            "data": data,
            "layout": {
                "title": {"text": f"{ticker} Chart"},
                "xaxis": {"title": {"text": "Date"}},
                "yaxis": {"title": {"text": "Price"}},
                "template": "plotly_white",
            },
        }

    try:
        if InteractivePlotter is None:
            figure = _fallback_plot_payload(df)
            fig_json = json.dumps(figure, default=str)
            return {
                "ticker": ticker,
                "strategy_name": strategy or "Custom Strategy",
                "figure": fig_json,
                "data": figure.get("data", []),
                "layout": figure.get("layout", {}),
            }

        plotter = InteractivePlotter(show_ribbons=False)
        fig = plotter.create_plot(
            df,
            ticker,
            strategy_content=strategy_content,
            indicator_params={
                "macd_fast": macd_fast,
                "macd_slow": macd_slow,
                "macd_signal": macd_signal,
                "rsi_period": rsi_period,
                "stoch_rsi_period": stoch_rsi_period,
                "stoch_rsi_k": stoch_rsi_k,
                "stoch_rsi_d": stoch_rsi_d,
                "supertrend_period": supertrend_period,
                "supertrend_multiplier": supertrend_multiplier,
                "candle_mode": candle_mode,
                "rsi_trigger": rsi_trigger,
                "stoch_trigger": stoch_trigger,
                "ema_overlay_periods": overlay_periods,
                "ema_overlay_specs": overlay_specs,
                "show_supertrend_overlay": supertrend_event_enabled,
            },
        )
        # Keep the long warm-up data for accurate indicators, but show only the
        # fixed chart window requested by the dashboard.
        display_end = pd.to_datetime(df["Date"], errors="coerce").max()
        if pd.notna(display_end):
            display_start = display_end - pd.Timedelta(days=safe_days)
            fig.update_xaxes(range=[display_start, display_end])
        # Fastapi JSONResponse or direct dict return will handle this.
        # But we need to ensure it's a DICT, not a JSON string,
        # because the frontend is now expecting the un-wrapped object.

        fig_json = fig.to_json()
        fig_dict = json.loads(fig_json)
        fig_dict.setdefault("data", []).append(_atr_stop_trace(df))
        fig_json = json.dumps(fig_dict, default=str)
        return {
            "ticker": ticker,
            "strategy_name": strategy or "Custom Strategy",
            "figure": fig_json,
            "data": fig_dict.get("data", []),
            "layout": fig_dict.get("layout", {}),
        }
    except Exception as e:

        logger.exception("Plotter failed for %s: %s", ticker, e)
        raise HTTPException(status_code=500, detail=f"Plot generation failed: {str(e)}")


@app.get("/api/ucits-catalogue")
async def ucits_catalogue(
    search: str | None = None,
    max_ter_pct: float | None = None,
    asset_class: str | None = None,
    issuer: str | None = None,
    distribution_policy: str | None = None,
    replication: str | None = None,
    fund_domicile: str | None = None,
    currency: str | None = None,
):
    """Search the curated ETF facts that complement Yahoo market data."""
    if max_ter_pct is not None and max_ter_pct < 0:
        raise HTTPException(status_code=422, detail="max_ter_pct must be non-negative")
    try:
        funds = filter_catalogue(
            load_catalogue(),
            search=search,
            max_ter_pct=max_ter_pct,
            asset_class=asset_class,
            issuer=issuer,
            distribution_policy=distribution_policy,
            replication=replication,
            fund_domicile=fund_domicile,
            currency=currency,
        )
    except CatalogueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"count": len(funds), "funds": funds, "data_source": "curated catalogue"}


@app.get("/fund-finder", response_class=HTMLResponse)
async def fund_finder(request: Request):
    """Render the simple ETF product-fact browser and comparison view."""
    return templates.TemplateResponse(
        request=request,
        name="fund_finder.html",
        context={},
    )


@app.get("/api/ucits-catalogue/compare")
async def ucits_catalogue_compare(tickers: str):
    """Return consistent ETF facts side by side for selected tickers."""
    try:
        funds = compare_catalogue(load_catalogue(), tickers.split(","))
    except CatalogueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"count": len(funds), "funds": funds, "data_source": "curated catalogue"}


@app.get("/api/screen/basic")
async def screen_basic():
    """Run the basic trend screen without the DSL/backtester pipeline."""
    db = get_db()
    conn = db._get_connection()
    query = """
        SELECT ticker, close, volume, supertrend, st_lower
        FROM etf_data 
        WHERE date = (SELECT MAX(date) FROM etf_data)
        AND close > st_lower
        ORDER BY volume DESC
        LIMIT 50
    """
    try:
        df = pd.read_sql_query(query, conn)
        matches = _format_basic_screen_matches(df)
        return {
            "matches": matches,
            "errors": [],
            "total_errors": 0,
            "total_candidates": len(matches),
        }
    except Exception:
        logger.exception("Basic screen failed")
        return {
            "matches": [],
            "errors": [{"ticker": "SYSTEM", "error": "Basic screen failed"}],
            "total_errors": 1,
            "total_candidates": 0,
        }


# ---------------------------------------------------------------------------
# Browser log relay — receives console.log/warn/error calls from the frontend
# and writes them into the same server-side log file.
# ---------------------------------------------------------------------------


@app.post("/api/log")
async def browser_log(request: Request):
    """Accept JSON log records from the browser and write them to the server log."""
    try:
        body = await request.json()
    except Exception:
        return {"status": "error", "detail": "invalid json"}

    level_map = {
        "debug": _logging_mod.DEBUG,
        "info": _logging_mod.INFO,
        "warn": _logging_mod.WARNING,
        "warning": _logging_mod.WARNING,
        "error": _logging_mod.ERROR,
    }
    browser_logger = _logging_mod.getLogger("browser")
    level = level_map.get(str(body.get("level", "info")).lower(), _logging_mod.INFO)
    message = str(body.get("message", ""))
    stack = body.get("stack")
    url = body.get("url", "")
    line = body.get("line", "")

    full_msg = message
    if url or line:
        full_msg += f"  [{url}:{line}]"
    if stack:
        full_msg += f"\n{stack}"

    browser_logger.log(level, full_msg)
    return {"status": "ok", "log_file": str(get_log_file())}


@app.post("/api/log/console")
async def save_console_logs(request: Request):
    """Receive batched console logs from the browser and save them to a console_TIME.log file."""
    import datetime
    from pathlib import Path

    try:
        body = await request.json()
        logs = body.get("logs", [])
    except Exception as e:
        logger.error("Failed to parse console logs request: %s", str(e))
        return {"status": "error", "detail": "invalid json"}

    if not logs:
        return {"status": "ok", "count": 0}

    try:
        logs_dir = Path("logs")
        logs_dir.mkdir(exist_ok=True)

        # Create console log file with timestamp
        now = datetime.datetime.now()
        console_log_file = logs_dir / f"console_{now.strftime('%Y%m%d_%H%M%S')}.log"

        # Write logs
        with open(console_log_file, "a", encoding="utf-8") as f:
            for log_entry in logs:
                timestamp = log_entry.get("timestamp", "")
                level = log_entry.get("level", "LOG")
                message = log_entry.get("message", "")
                f.write(f"[{timestamp}] {level}: {message}\n")

        logger.info(
            "Console logs saved: %d entries to %s", len(logs), console_log_file.name
        )

        # Apply retention policy: keep only 3 most recent console logs
        cleanup_old_logs(logs_dir, "console_", max_keep=3)

        return {"status": "ok", "count": len(logs), "file": str(console_log_file.name)}
    except Exception as e:
        logger.error("Error saving console logs: %s", str(e), exc_info=True)
        return {"status": "error", "detail": str(e)}


def cleanup_old_logs(logs_dir: Path, prefix: str, max_keep: int = 3):
    """Keep only the max_keep most recent log files with the given prefix."""
    import os

    try:
        log_files = sorted(
            [f for f in logs_dir.glob(f"{prefix}*.log")],
            key=lambda x: os.path.getctime(x),
            reverse=True,
        )

        # Remove all but the most recent max_keep files
        for old_file in log_files[max_keep:]:
            try:
                old_file.unlink()
                logger.info("Deleted old log file: %s", old_file.name)
            except Exception as e:
                logger.warning("Could not delete %s: %s", old_file.name, str(e))
    except Exception as e:
        logger.warning("Error during log cleanup for %s: %s", prefix, str(e))


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app_fast:app", host="127.0.0.1", port=5000, reload=True)
