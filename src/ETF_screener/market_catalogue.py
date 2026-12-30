"""Registration and status helpers for the server's market catalogues."""

import json
from pathlib import Path
from uuid import uuid4

from ETF_screener.kronos_history import lock_kronos_file


INACTIVE_STATUSES = {"invalid", "blacklisted", "delisted", "inactive"}


def _read_catalogue(path: Path) -> dict:
    try:
        catalogue = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return catalogue if isinstance(catalogue, dict) else {}


def registered_tickers(path: Path) -> dict[str, dict]:
    return {
        ticker: entry
        for ticker, entry in _read_catalogue(path).items()
        if isinstance(entry, dict)
        and (entry.get("source") == "manual" or entry.get("discovered_listing") is True)
        and entry.get("status", "active") == "active"
    }


def inactive_tickers(path: Path) -> set[str]:
    return {
        ticker.upper()
        for ticker, entry in _read_catalogue(path).items()
        if isinstance(entry, dict) and str(entry.get("status", "active")).lower() in INACTIVE_STATUSES
    }


def write_catalogue_json(path: Path, payload: dict, *, newline: str = "\n") -> None:
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(payload, indent=2) + newline, encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def catalogue_lock(root: Path, market: str):
    lock_target = root / "logs" / f"market-catalogue-{market}.json"
    lock_target.parent.mkdir(parents=True, exist_ok=True)
    return lock_kronos_file(lock_target)
