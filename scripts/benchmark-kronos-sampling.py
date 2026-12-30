"""Benchmark cumulative Kronos paths outside the live worker and cache."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
import platform
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from kronos_target_research import (
    forecast_environment, forecast_key, forecast_paths, input_candles,
    load_frame, load_predictor,
)
from ETF_screener.kronos_forecast_cache import ForecastCache
from ETF_screener.kronos_outcomes import score_path_summaries
from ETF_screener.kronos_sampling import iter_path_chunks


MAX_PATHS = 4096


def peak_rss_mib():
    try:
        import resource
    except ImportError:
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024**2 if platform.system() == "Darwin" else 1024)


def cpu_sensors():
    for path in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (path / "name").read_text().strip() == "coretemp":
                yield from path.glob("temp*_input")
        except OSError:
            continue


def thermal_samples(sensors, readings, stop):
    while not stop.is_set():
        for sensor in sensors:
            try:
                readings.append(int(sensor.read_text()) / 1000)
            except (OSError, ValueError):
                continue
        stop.wait(1)


def report(**values):
    print(json.dumps(values), flush=True)


def benchmark(args, cache_dir):
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    version = torch.__version__
    runtime = (
        f"{platform.system()}:{platform.machine()}:{platform.processor()}:"
        f"{version}:{torch.__config__.parallel_info()}:{args.threads}"
    )
    environment = forecast_environment("cpu") + runtime.encode()
    cache = ForecastCache(Path(cache_dir) / "chunks.sqlite3")
    frame = load_frame(args.prices)
    snapshot = frame.loc[frame.Date <= pd.Timestamp(args.session)]
    if len(snapshot) < args.lookback or snapshot.Date.iloc[-1].date().isoformat() != args.session:
        raise ValueError("Need a full lookback ending on the requested session")
    candles = input_candles(snapshot, args.lookback)
    dates = snapshot.Date.tail(len(candles)).reset_index(drop=True)
    future = pd.Series(pd.bdate_range(dates.iloc[-1] + pd.Timedelta(days=1), periods=args.days))
    forecast_id = forecast_key(environment, candles, dates, future, args.days, args.chunk_size, args.seed)
    predictor = None
    generated_paths = 0
    sampling_seconds = 0.0
    sampling_cpu = 0.0
    model_load_seconds = None

    def generate(count, seed):
        nonlocal predictor, generated_paths, sampling_seconds, sampling_cpu, model_load_seconds
        if predictor is None:
            started = time.monotonic()
            with redirect_stdout(sys.stderr):
                predictor = load_predictor("cpu")
            model_load_seconds = time.monotonic() - started
        started = time.monotonic()
        cpu_started = time.process_time()
        prices = forecast_paths(
            predictor, candles, dates, future, days=args.days, paths=count, seed=seed
        )
        sampling_seconds += time.monotonic() - started
        sampling_cpu += time.process_time() - cpu_started
        generated_paths += count
        return prices

    readings = []
    stop = threading.Event()
    sampler = threading.Thread(target=thermal_samples, args=(list(cpu_sensors()), readings, stop), daemon=True)
    stages = set(args.stages)
    started = time.monotonic()
    report(event="start", input=args.prices.name, session=args.session, threads=args.threads,
           chunk_size=args.chunk_size, days=args.days, lookback=args.lookback,
           seed=args.seed, stages=args.stages, torch=version)
    sampler.start()
    try:
        chunks = []
        for prices, _ in iter_path_chunks(
            forecast_id, args.seed, args.chunk_size, max(stages), generate, cache
        ):
            chunks.append(prices)
            paths = len(chunks) * args.chunk_size
            elapsed = time.monotonic() - started
            if paths in stages:
                target, profit = score_path_summaries(np.concatenate(chunks), args.profit_pct)
                report(event="stage", paths=paths, generated_paths=generated_paths,
                       elapsed_seconds=round(elapsed, 2), sampling_seconds=round(sampling_seconds, 2),
                       paths_per_second=round(generated_paths / sampling_seconds, 3) if sampling_seconds else None,
                       model_load_seconds=model_load_seconds, peak_rss_mib=peak_rss_mib(),
                       cpu_cores=round(sampling_cpu / sampling_seconds, 2) if sampling_seconds else None,
                       peak_cpu_c=max(readings, default=None), target_score=target,
                       profit_score=profit)
            if elapsed >= args.max_seconds and paths < max(stages):
                report(event="budget_reached", paths=paths, elapsed_seconds=round(elapsed, 2))
                return
    finally:
        stop.set()
        sampler.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prices", type=Path, required=True, help="One ticker's price Parquet file")
    parser.add_argument("--session", required=True, help="Fixed signal date in YYYY-MM-DD format")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--lookback", type=int, default=256)
    parser.add_argument("--profit-pct", type=float, default=15)
    parser.add_argument("--seed", type=int, default=20261120)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--chunk-size", type=int, default=32)
    parser.add_argument("--stages", type=int, nargs="+", default=[64, 128, 256, 512, 1024])
    parser.add_argument("--max-seconds", type=float, default=240, help="Stop after the current chunk")
    parser.add_argument("--cache-dir", type=Path, help="Dedicated benchmark directory for resuming")
    args = parser.parse_args()
    if not (1 <= args.threads <= 12 and 1 <= args.chunk_size <= 64
            and 1 <= args.days <= 90 and 1 <= args.lookback <= 512
            and args.max_seconds > 0 and args.profit_pct > 0):
        parser.error("Invalid threads, chunk size, forecast settings, or time limit")
    if any(n <= 0 or n > MAX_PATHS or n % args.chunk_size for n in args.stages):
        parser.error("Stages must be positive multiples of chunk size, up to 4096")
    if args.cache_dir:
        benchmark(args, args.cache_dir)
        return
    with tempfile.TemporaryDirectory(prefix="kronos-benchmark-") as directory:
        benchmark(args, directory)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        report(event="interrupted")
        raise SystemExit(130)
