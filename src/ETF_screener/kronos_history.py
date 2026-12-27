"""Keep an append-only logical history of completed Kronos score observations."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from uuid import uuid4

import pandas as pd

from ETF_screener.dataframe_utils import concat_frames


ROOT = Path(__file__).resolve().parents[2]
HISTORY = ROOT / "data/kronos/history.parquet"
RUN_ROOTS = (
    ROOT / "data/kronos/automated-runs",
    ROOT / "data/kronos/dashboard-runs",
    ROOT / "data/kronos/follow-through-runs",
)
SETTING_KEYS = (
    "universe", "max_stocks", "min_turnover", "min_price", "max_price",
    "recent_gain_days", "min_recent_gain_pct", "min_volume_ratio",
    "max_drawdown_pct", "min_20d_return_pct", "max_20d_return_pct",
    "min_range_pct", "profit_pct", "days", "paths", "lookback", "seed", "device",
)


@contextmanager
def lock_kronos_file(path: Path):
    """Serialize writers without leaving a stale lock after process exit."""
    lock_path = path.with_suffix(".lock")
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            deadline = time.monotonic() + 300
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for {lock_path}")
                    time.sleep(0.1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _run_rows(directory: Path, source: str) -> pd.DataFrame:
    observations = directory / "observations.csv"
    summary_path = directory / "summary.json"
    frame = pd.read_csv(observations)
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if summary.get("published", summary.get("scored")) != len(frame):
        raise ValueError(f"Kronos run count mismatch: {directory}")
    if frame.empty:
        return frame
    parameters = summary.get("parameters", {})
    frame.insert(0, "run_id", directory.name)
    frame.insert(1, "run_source", source)
    frame.insert(
        2,
        "run_completed_at_utc",
        datetime.fromtimestamp(summary_path.stat().st_mtime, timezone.utc).isoformat(),
    )
    frame["method_version"] = summary.get("method_version")
    frame["eligible_count"] = summary.get("candidate_selection", {}).get("eligible_count")
    for key in SETTING_KEYS:
        frame[f"setting_{key}"] = parameters.get(key)
    frame["setting_dslx"] = parameters.get("dslx")
    return frame


def sync_history(
    history_path: Path = HISTORY,
    run_roots: tuple[Path, ...] = RUN_ROOTS,
) -> tuple[int, int]:
    """Add every completed run missing from the Parquet archive.

    Returns the number of newly imported runs and total observation rows.
    Existing rows remain when their source run directory is removed.
    """
    history_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_kronos_file(history_path):
        existing = pd.read_parquet(history_path) if history_path.is_file() else pd.DataFrame()
        known = (
            set(existing["run_source"].astype(str) + "/" + existing["run_id"].astype(str))
            if not existing.empty else set()
        )
        additions = []
        imported = 0
        for root in run_roots:
            if not root.is_dir():
                continue
            for directory in sorted(root.iterdir()):
                if not directory.is_dir():
                    continue
                if not (directory / "summary.json").is_file() or not (directory / "observations.csv").is_file():
                    continue
                identity = f"{root.name}/{directory.name}"
                if identity in known:
                    continue
                frame = _run_rows(directory, root.name)
                if frame.empty:
                    continue
                additions.append(frame)
                imported += 1
        if not additions:
            return 0, len(existing)
        frames = ([existing] if not existing.empty else []) + additions
        combined = concat_frames(frames)
        combined = combined.drop_duplicates(
            ["run_source", "run_id", "ticker", "signal_date"], keep="last"
        )
        temporary = history_path.with_name(f".{history_path.name}.{uuid4().hex}.tmp")
        try:
            combined.to_parquet(temporary, index=False)
            os.replace(temporary, history_path)
        finally:
            temporary.unlink(missing_ok=True)
        return imported, len(combined)


if __name__ == "__main__":
    runs, rows = sync_history()
    print(f"Kronos history: imported {runs} runs; {rows} rows in {HISTORY}")
