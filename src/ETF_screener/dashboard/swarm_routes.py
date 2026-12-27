"""On-demand Nasdaq swarm replays."""

from datetime import date
import logging
from pathlib import Path
import sqlite3
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

from ETF_screener.config_loader import get_paths
from ETF_screener.swarm_backtest import run_swarm_backtest


router = APIRouter()
_run_lock = Lock()
logger = logging.getLogger(__name__)


@router.post("/api/backtest/swarm")
def swarm_backtest(
    start: date,
    end: date | None = None,
    seed: Annotated[int, Query(ge=0, le=2**32 - 1)] = 42,
    capacity: Annotated[int, Query(ge=1)] = 3,
    rent: Annotated[float | None, Query(ge=0, allow_inf_nan=False)] = None,
) -> dict:
    if not _run_lock.acquire(blocking=False):
        raise HTTPException(409, "A Swarm backtest is already running.")
    try:
        db_path = Path(get_paths()["data"]["etf_db"])
        return run_swarm_backtest(db_path, start, end, seed=seed, capacity=capacity, rent=rent)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (OSError, sqlite3.Error) as exc:
        logger.exception("Could not read Swarm backtest inputs")
        raise HTTPException(503, "Swarm could not read its settings or the local price store.") from exc
    finally:
        _run_lock.release()
