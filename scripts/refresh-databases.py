"""Incrementally refresh the selected market catalogues once."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import sys
import threading
import time as clock_time
from collections import deque
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ETF_screener.environment import get_setting
from ETF_screener.config_loader import get_paths
from ETF_screener.market_catalogue import registered_tickers
from ETF_screener.market_data_service import MarketDataRefresher
from ETF_screener.market_sessions import session_on_or_before
from ETF_screener.storage_probe import verify_external_storage
from ETF_screener.yfinance_fetcher import YFinanceFetcher


SOURCES = ("xetra", "sweden", "nasdaq", "norway", "denmark")
ROOT = Path(__file__).resolve().parents[1]
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
MARKET_READY = {
    "xetra": ("Europe/Berlin", time(18, 15)),
    "sweden": ("Europe/Stockholm", time(18, 15)),
    "norway": ("Europe/Oslo", time(17, 15)),
    "denmark": ("Europe/Copenhagen", time(17, 45)),
    "nasdaq": ("America/New_York", time(16, 45)),
}
PROBE_TIMEOUT_SECONDS = 90
STORAGE_READY_DELAYS = (5, 10, 20, 40, 80)


def ready_paths() -> dict:
    for attempt in range(len(STORAGE_READY_DELAYS) + 1):
        try:
            paths = get_paths()
            verify_external_storage(paths)
            return paths
        except RuntimeError as exc:
            if "Stock Screener storage is unavailable" not in str(exc):
                raise
            if attempt == len(STORAGE_READY_DELAYS):
                raise
            delay = STORAGE_READY_DELAYS[attempt]
            print(
                f"External storage is not ready; retrying in {delay} seconds "
                f"({attempt + 1}/{len(STORAGE_READY_DELAYS)}).",
                flush=True,
            )
            clock_time.sleep(delay)
    raise AssertionError("Unreachable storage readiness state")


def latest_ready_session(source: str, now: datetime) -> date:
    zone, ready_at = MARKET_READY[source]
    local = now.astimezone(ZoneInfo(zone))
    session = local.date()
    if local.time() < ready_at:
        session -= timedelta(days=1)
    return session_on_or_before(source, session)


def manual_intraday_session(now: datetime, completed_session: date) -> date | None:
    """Use today's Nasdaq bar during a manual refresh while trading is open."""
    local = now.astimezone(ZoneInfo("America/New_York"))
    if (
        session_on_or_before("nasdaq", local.date()) == local.date()
        and time(9, 30) <= local.time() < MARKET_READY["nasdaq"][1]
        and 0 < (local.date() - completed_session).days <= 3
    ):
        return local.date()
    return None


def main(*, sleep_prevented: bool | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manual", action="store_true", help="Check all markets immediately.")
    parser.add_argument(
        "--sources", nargs="+", choices=SOURCES,
        help="Override the configured market sources for this run.",
    )
    parser.add_argument(
        "--complete", action="store_true",
        help="Finish the full eligible session before downstream jobs run.",
    )
    parser.add_argument("--idle", action="store_true", help="Stay quiet when no session is due.")
    parser.add_argument("--probe", action="store_true", help="Check Nasdaq availability before refreshing.")
    parser.add_argument(
        "--wait-ready", action="store_true",
        help="After a wake, wait and verify current Yahoo bars before the full refresh.",
    )
    parser.add_argument(
        "--progress-events", action="store_true",
        help="Print structured progress events for an interactive launcher.",
    )
    parser.add_argument(
        "--stream-dslx", action="store_true",
        help="Update DSLX prospects as eligible session bars are saved.",
    )
    parser.add_argument(
        "--discover-listings", action="store_true",
        help="Check exchange listing feeds before planning the price refresh.",
    )
    args = parser.parse_args()
    if args.probe and args.wait_ready:
        parser.error("--probe and --wait-ready cannot be combined")
    try:
        db_path = ready_paths()["data"]["etf_db"]
    except RuntimeError as exc:
        if "Stock Screener storage is unavailable" not in str(exc):
            raise
        print(f"External storage preflight failed: {exc}", file=sys.stderr, flush=True)
        return 5
    db_key = str(Path(db_path).resolve())
    state_path = ROOT / "logs/database-refresh-sessions.json"
    checked_registrations: dict[str, list[str]] = {}
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        checked = {}
        if state["database"] == db_key and isinstance(state["sessions"], dict):
            for source, marker in state["sessions"].items():
                if source in SOURCES:
                    checked[source] = session_on_or_before(
                        source, date.fromisoformat(marker)
                    ).isoformat()
            checked_registrations = state.get("registered_tickers", state.get("manual_tickers", {}))
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        checked = {}

    settings = json.loads(
        (ROOT / "config/logon-refresh.json").read_text(encoding="utf-8")
    )
    sources = args.sources if args.sources is not None else settings.get("sources")
    if (
        not isinstance(sources, list)
        or not sources
        or any(not isinstance(source, str) or source not in SOURCES for source in sources)
        or len(set(sources)) != len(sources)
    ):
        raise ValueError(f"sources must be a nonempty list without duplicates from {SOURCES}")
    for key in (
        "log_every_successes", "keep_progress_entries",
        "no_data_streak_limit", "max_tickers_per_run",
    ):
        if type(settings.get(key)) is not int or settings[key] < 1:
            raise ValueError(f"{key} must be a positive integer")
    for key, default, minimum in (
        ("wake_settle_seconds", 30, 0),
        ("readiness_retry_seconds", 45, 0),
        ("readiness_attempts", 4, 1),
    ):
        value = settings.get(key, default)
        if type(value) is not int or value < minimum:
            raise ValueError(f"{key} must be an integer of at least {minimum}")
        settings[key] = value
    age_hours = settings.get("max_intraday_age_hours", 4)
    if type(age_hours) is not int or not 1 <= age_hours <= 24:
        raise ValueError("max_intraday_age_hours must be an integer from 1 to 24")
    probe_symbols = settings.get("probe_symbols")
    if (
        not isinstance(probe_symbols, list)
        or len(probe_symbols) != 2
        or any(not isinstance(symbol, str) or not symbol.isalnum() for symbol in probe_symbols)
        or len(set(probe_symbols)) != 2
    ):
        raise ValueError("probe_symbols must contain two distinct plain tickers")

    now = datetime.now(timezone.utc)
    sessions = {source: latest_ready_session(source, now) for source in sources}
    intraday_session = None
    if args.manual and "nasdaq" in sessions:
        intraday_session = manual_intraday_session(now, sessions["nasdaq"])
        if intraday_session is not None:
            sessions["nasdaq"] = intraday_session
    if args.discover_listings:
        from ETF_screener.listing_discovery import discover_listings

        discover_listings(ROOT, sources, now)
    registered_symbols = {
        source: sorted(registered_tickers(ROOT / "config" / f"{source}.json"))
        for source in sources
    }
    due = [
        source for source, session in sessions.items()
        if args.manual or checked.get(source) != session.isoformat()
        or checked_registrations.get(source, []) != registered_symbols[source]
    ]
    if not due:
        if not args.idle:
            print("Latest eligible market sessions were already checked.")
        return 4 if args.probe else 0

    if sleep_prevented is not None:
        print(
            "Windows keep-awake request active for this refresh."
            if sleep_prevented
            else "Windows did not accept the keep-awake request. The refresh may pause if the PC sleeps.",
            flush=True,
        )

    def provider_ready(label: str) -> bool:
        fetcher = YFinanceFetcher()
        for symbol in probe_symbols:
            outcome: dict[str, object] = {}

            def check_symbol() -> None:
                try:
                    frame = fetcher.fetch_historical_data(
                        symbol,
                        start_date=sessions["nasdaq"],
                        end_date=datetime.now(timezone.utc),
                    )
                    latest = frame["Date"].max().date()
                    if latest < sessions["nasdaq"]:
                        raise ValueError(f"latest bar is {latest}")
                except Exception as exc:
                    outcome["error"] = exc

            probe_thread = threading.Thread(target=check_symbol, daemon=True)
            probe_thread.start()
            probe_thread.join(PROBE_TIMEOUT_SECONDS)
            if probe_thread.is_alive():
                print(
                    f"Nasdaq {label} unavailable: {symbol}: timed out after "
                    f"{PROBE_TIMEOUT_SECONDS} seconds",
                    flush=True,
                )
                return False
            if "error" in outcome:
                print(f"Nasdaq {label} unavailable: {symbol}: {outcome['error']}", flush=True)
                return False
        return True

    if args.probe or args.wait_ready:
        if due != ["nasdaq"]:
            raise ValueError("Readiness checks require Nasdaq as the only selected source")

    if args.probe:
        if not provider_ready("probe"):
            return 4
        print(
            f"Nasdaq probe recovered for {sessions['nasdaq']}: "
            f"{', '.join(probe_symbols)} returned current bars. Starting refresh.",
            flush=True,
        )
    if args.wait_ready:
        delay = settings["wake_settle_seconds"]
        print(f"Wake readiness: allowing {delay} seconds for network reconnection.", flush=True)
        if delay:
            clock_time.sleep(delay)
        for attempt in range(1, settings["readiness_attempts"] + 1):
            print(
                f"Wake readiness: checking Yahoo bars "
                f"({attempt}/{settings['readiness_attempts']}).",
                flush=True,
            )
            if provider_ready("readiness check"):
                print(
                    f"Wake readiness confirmed: {', '.join(probe_symbols)} "
                    f"returned {sessions['nasdaq']} bars. Starting refresh.",
                    flush=True,
                )
                break
            if attempt == settings["readiness_attempts"]:
                print("Wake readiness failed; deferring the full refresh.", flush=True)
                return 4
            clock_time.sleep(settings["readiness_retry_seconds"])

    interval = settings["log_every_successes"]
    progress = ROOT / "logs/logon-database-refresh-progress.log"
    progress.parent.mkdir(parents=True, exist_ok=True)
    entries = deque(maxlen=settings["keep_progress_entries"])
    if progress.exists():
        with progress.open(encoding="utf-8") as existing:
            entries.extend(existing)
    temporary = progress.with_suffix(".tmp")

    def save_progress() -> None:
        temporary.write_text("".join(entries), encoding="utf-8")
        temporary.replace(progress)

    save_progress()
    successes = 0
    refreshed_tickers: list[str] = []
    no_data_streak = 0
    reported_failures = 0
    unexpected_failures = 0
    storage_disconnected = False
    cancel_event = threading.Event()
    last_progress_phase: str | None = None
    live_scan = None

    def report_progress(event: dict) -> None:
        nonlocal last_progress_phase
        phase = str(event.get("phase", ""))
        detail = str(event.get("detail", ""))
        match = re.match(r"^(\d+)/(\d+) tickers processed .* (\d+) failed$", detail)
        if match:
            completed, total, failures = map(int, match.groups())
            if completed % 25 and completed != total:
                return
            payload = {
                "phase": phase, "completed": completed,
                "total": total, "failed": failures,
                "pct": event.get("pct", 0),
            }
        elif phase != last_progress_phase or not event.get("active", True):
            payload = {
                "phase": phase, "detail": detail,
                "pct": event.get("pct", 0),
            }
        else:
            return
        last_progress_phase = phase
        print("REFRESH_PROGRESS " + json.dumps(payload), flush=True)

    def record_success(symbol: str) -> None:
        nonlocal successes, no_data_streak
        successes += 1
        no_data_streak = 0
        if get_setting("EMIT_TICKER_EVENTS") == "1":
            refreshed_tickers.append(symbol)
        if live_scan is not None:
            try:
                live_scan.ticker_saved(symbol)
            except Exception as exc:
                print(f"{source} live DSLX failed for {symbol}: {exc}", file=sys.stderr, flush=True)
        if successes % interval == 0:
            timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
            entries.append(
                f"[{timestamp}] {successes} tickers refreshed this run"
                f" · {source} · {symbol}\n"
            )
            save_progress()

    def record_failure(symbol: str, exc: Exception) -> None:
        nonlocal no_data_streak, reported_failures, unexpected_failures, storage_disconnected
        reported_failures += 1
        message = str(exc)
        if (
            getattr(exc, "winerror", None) == 433
            or "Stock Screener storage is unavailable" in message
            or "device which does not exist" in message.lower()
        ) and not cancel_event.is_set():
            storage_disconnected = True
            print(
                f"External price storage disconnected while processing {symbol}; "
                f"stopping refresh so it can resume when the drive is available. "
                f"Cause: {type(exc).__name__}: {exc}",
                file=sys.stderr,
                flush=True,
            )
            cancel_event.set()
        if reported_failures <= 10 or reported_failures % 100 == 0:
            print(
                f"Ticker failure {reported_failures} ({symbol}): "
                f"{type(exc).__name__}: {message[:300]}",
                file=sys.stderr,
                flush=True,
            )
        if "No data found" in message or "No rows returned" in message:
            no_data_streak += 1
        else:
            no_data_streak = 0
            unexpected_failures += 1
        if no_data_streak >= settings["no_data_streak_limit"] and not cancel_event.is_set():
            if source == "nasdaq" and provider_ready("circuit-breaker check"):
                print(
                    f"Provider is healthy after {no_data_streak} consecutive "
                    f"symbol-specific no-data responses; continuing {source} "
                    f"(last: {symbol}).",
                    flush=True,
                )
                no_data_streak = 0
            else:
                print(
                    f"Provider returned no data for {no_data_streak} consecutive "
                    f"tickers and the reference check failed; stopping {source} "
                    f"to avoid further requests (last: {symbol}).",
                    file=sys.stderr,
                    flush=True,
                )
                cancel_event.set()

    failed = False
    partial = False
    for source in due:
        if cancel_event.is_set():
            break
        refreshed_tickers.clear()
        no_data_streak = 0
        reported_failures = 0
        unexpected_failures = 0
        refresher = None
        live_scan = None
        try:
            session = sessions[source]
            market_zone, market_ready_time = MARKET_READY[source]
            ready_cutoff = datetime.combine(
                session, market_ready_time, tzinfo=ZoneInfo(market_zone)
            ).astimezone(timezone.utc)
            print(f"Refreshing {source} from yfinance (eligible session: {session})...", flush=True)
            if get_setting("YAHOO_DIAGNOSTICS") == "1":
                import yfinance as yf

                print(
                    "YAHOO_DIAGNOSTIC " + json.dumps({
                        "kind": "run_context", "pid": os.getpid(),
                        "utc": datetime.now(timezone.utc).isoformat(),
                        "source": source, "eligible_session": session.isoformat(),
                        "yfinance_version": yf.__version__,
                        "request_interval_seconds": get_setting(
                            "YAHOO_REQUEST_INTERVAL", "1.0"
                        ),
                    }),
                    flush=True,
                )
            refresher = MarketDataRefresher(
                db_path=db_path, etfs_file=f"config/{source}.json"
            )
            if args.stream_dslx and not (source == "nasdaq" and intraday_session is not None):
                from ETF_screener.continuous_runner import LiveProspectScan

                try:
                    live_scan = LiveProspectScan(ROOT / "data", source, session, refresher.db)
                    live_scan.resume(session, ready_cutoff)
                except Exception as exc:
                    print(f"{source} live DSLX setup failed: {exc}", file=sys.stderr, flush=True)
            result = refresher.refresh_market_data(
                depth=180,
                stale_after_days=0,
                force=False,
                max_workers=1,
                rebuild_shortlist=False,
                progress_callback=report_progress if args.progress_events else None,
                on_ticker_refreshed=record_success,
                on_ticker_failed=record_failure,
                cancel_event=cancel_event,
                expected_market_day=session,
                recheck_before=(
                    now - timedelta(hours=age_hours)
                    if args.manual and source == "nasdaq" and intraday_session is not None
                    else ready_cutoff
                ),
                max_tickers=(
                    None if args.manual or args.complete
                    else settings["max_tickers_per_run"]
                ),
            )
            partial |= bool(result.get("remaining_tickers"))
            completed = (
                not result.get("cancelled")
                and not result.get("remaining_tickers")
                and (not result.get("failed") or (
                    result.get("refreshed")
                    and reported_failures == result["failed"]
                    and not unexpected_failures
                ))
            )
            failed |= bool(result.get("cancelled")) or (
                not completed and not bool(result.get("remaining_tickers"))
            )
            if completed:
                for symbol in dict.fromkeys(refreshed_tickers):
                    print(
                        "REFRESH_TICKER " + json.dumps({
                            "source": source,
                            "ticker": symbol,
                            "session": session.isoformat(),
                        }),
                        flush=True,
                    )
            if completed and get_setting("QUEUE_SESSION") == "1":
                from server_kronos_queue import SOURCES as kronos_sources, enqueue_session

                if source in kronos_sources:
                    # Recover earlier partial passes, even after a crash before notification.
                    written = refresher.db.get_session_write_times(session)
                    tracked = refresher._load_tracked_tickers()
                    enqueue_session(source, session.isoformat(), set(tracked).intersection(written))
            if not args.manual and completed:
                checked[source] = session.isoformat()
                checked_registrations[source] = registered_symbols[source]
                temporary_state = state_path.with_suffix(".tmp")
                temporary_state.write_text(
                    json.dumps({
                        "database": db_key, "sessions": checked,
                        "registered_tickers": checked_registrations,
                    }, indent=2) + "\n",
                    encoding="utf-8",
                )
                temporary_state.replace(state_path)
            print(
                json.dumps(
                    {"source": source, "result": result, "completed": completed},
                    default=str,
                ),
                flush=True,
            )
        except Exception as exc:
            failed = True
            print(f"{source} refresh failed: {exc}", file=sys.stderr, flush=True)
        finally:
            if refresher is not None:
                refresher.db.close()
    return 5 if storage_disconnected else 1 if failed else 3 if partial else 0


def run() -> int:
    if sys.platform != "win32":
        return main()
    set_execution_state = ctypes.windll.kernel32.SetThreadExecutionState
    set_execution_state.argtypes = [ctypes.c_uint32]
    set_execution_state.restype = ctypes.c_uint32
    previous = set_execution_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    try:
        return main(sleep_prevented=bool(previous))
    finally:
        if previous:
            set_execution_state(ES_CONTINUOUS)


if __name__ == "__main__":
    raise SystemExit(run())
