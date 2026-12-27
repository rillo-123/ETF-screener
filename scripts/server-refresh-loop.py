"""Continuously check eligible market sessions and trigger the Kronos service."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from server_kronos_queue import CONFIG as KRONOS_CONFIG, enqueue_ticker

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv/bin/python"
LOCK = ROOT / "logs/server-refresh.lock"
REFRESH = ROOT / "scripts/refresh-databases.py"


def refresh_once(*, queue_kronos: bool = True) -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    environment["ETF_SCREENER_YAHOO_REQUEST_INTERVAL"] = "1.0"
    environment.pop("ETF_SCREENER_EMIT_TICKER_EVENTS", None)
    environment.pop("ETF_SCREENER_QUEUE_SESSION", None)
    if queue_kronos:
        environment["ETF_SCREENER_QUEUE_SESSION"] = "1"
    with subprocess.Popen(
        [
            str(PYTHON), "-u", str(REFRESH), "--complete", "--idle",
            "--sources", "xetra", "sweden", "nasdaq",
        ],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    ) as worker:
        assert worker.stdout is not None
        for line in worker.stdout:
            if line.startswith("REFRESH_TICKER "):
                if not queue_kronos:
                    continue
                try:
                    event = json.loads(line[len("REFRESH_TICKER "):])
                    enqueue_ticker(
                        event["source"], event["ticker"], event["session"]
                    )
                except (KeyError, TypeError, ValueError) as exc:
                    print(f"Invalid refresh ticker event: {exc}", flush=True)
                continue
            print(line, end="", flush=True)
        code = worker.wait()
    return code


def main() -> None:
    import fcntl

    LOCK.parent.mkdir(parents=True, exist_ok=True)
    print("Continuous market refresh started; Yahoo request spacing is 1 second.", flush=True)
    while True:
        with LOCK.open("a+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                time.sleep(1)
                continue
            try:
                options = json.loads(KRONOS_CONFIG.read_text(encoding="utf-8"))
                code = refresh_once(queue_kronos=options.get("enabled", True))
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
        time.sleep(300 if code == 0 else 900)


if __name__ == "__main__":
    main()
