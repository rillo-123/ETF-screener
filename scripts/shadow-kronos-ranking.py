"""Run an isolated adaptive top-k and two fixed-budget comparisons."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import platform
import time

import numpy as np
import pandas as pd
import torch

from kronos_target_research import (
    forecast_environment, forecast_key, forecast_paths, input_candles,
    load_frame, load_predictor,
)
from ETF_screener.kronos_forecast_cache import ForecastCache
from ETF_screener.kronos_outcomes import score_path_summaries
from ETF_screener.kronos_racing import rank_candidates
from ETF_screener.kronos_sampling import iter_path_chunks


def sample_cohort(args):
    started = time.monotonic()
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    runtime = f"{platform.platform()}:{torch.__config__.parallel_info()}:{args.threads}"
    environment = forecast_environment("cpu") + runtime.encode()
    args.output.mkdir(parents=True, exist_ok=True)
    inputs = {}
    future = pd.Series(pd.bdate_range(
        pd.Timestamp(args.session) + pd.Timedelta(days=1), periods=args.days
    ))
    for symbol in args.tickers:
        frame = load_frame(args.prices / f"{symbol.lower()}_data.parquet")
        snapshot = frame.loc[frame.Date <= pd.Timestamp(args.session)]
        if len(snapshot) < args.lookback or snapshot.Date.iloc[-1].date().isoformat() != args.session:
            raise ValueError(f"{symbol} needs a full lookback ending on {args.session}")
        candles = input_candles(snapshot, args.lookback)
        dates = snapshot.Date.tail(len(candles)).reset_index(drop=True)
        forecast_id = forecast_key(environment, candles, dates, future, args.days, args.chunk_size, 0)
        inputs[symbol] = (candles, dates, forecast_id)

    manifest = {
        "session": args.session, "days": args.days, "lookback": args.lookback,
        "profit_pct": args.profit_pct, "chunk_size": args.chunk_size,
        "stages": args.stages, "top_k": args.top_k, "error": args.error, "seed": args.seed,
        "inputs": {symbol: values[2] for symbol, values in inputs.items()},
    }
    manifest_path = args.output / "manifest.json"
    if manifest_path.exists():
        if json.loads(manifest_path.read_text(encoding="utf-8")) != manifest:
            raise ValueError("The benchmark inputs or settings changed. Use a new output directory.")
    else:
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if args.prepare_only:
        print(f"Validated {len(inputs)} frozen ticker snapshots.", flush=True)
        return

    max_paths = args.stages[-1]
    chunks_needed = 2 * len(inputs) * max_paths // args.chunk_size
    cache = ForecastCache(args.output / "chunks.sqlite3", limit=chunks_needed)
    predictor = None
    generated_paths = 0

    def sample(symbol, paths, seed):
        nonlocal predictor, generated_paths
        candles, dates, forecast_id = inputs[symbol]
        digest = hashlib.sha256(f"{seed}:{symbol}".encode()).digest()
        ticker_seed = int.from_bytes(digest[:8], "little")

        def generate(count, chunk_seed):
            nonlocal predictor, generated_paths
            if time.monotonic() - started >= args.max_seconds:
                raise TimeoutError("Time limit reached. Saved chunks can be resumed.")
            if predictor is None:
                predictor = load_predictor("cpu")
            result = forecast_paths(predictor, candles, dates, future, days=args.days,
                                    paths=count, seed=chunk_seed)
            generated_paths += count
            if generated_paths % 256 == 0:
                print(f"Generated {generated_paths} paths in this run.", flush=True)
            return result

        summaries = [chunk for chunk, _ in iter_path_chunks(
            forecast_id, ticker_seed, args.chunk_size, paths, generate, cache
        )]
        scores = score_path_summaries(np.concatenate(summaries), args.profit_pct)
        return tuple(round(score * paths) for score in scores)

    adaptive = rank_candidates(
        args.tickers, args.stages, args.top_k, args.error,
        lambda symbol, paths: sample(symbol, paths, args.seed),
    )
    selected = {row.symbol for row in adaptive[:args.top_k]}
    adaptive_paths = sum(row.paths for row in adaptive)
    print(f"Adaptive selection assigned {adaptive_paths} paths.", flush=True)

    def fixed(seed, paths):
        rows = []
        for symbol in args.tickers:
            hits, profit_hits = sample(symbol, paths, seed)
            rows.append({"symbol": symbol, "hits": hits, "profit_hits": profit_hits})
        return sorted(rows, key=lambda row: (-row["hits"], row["symbol"]))

    def top(rows):
        return {row["symbol"] for row in rows[:args.top_k]}

    fixed_same = fixed(args.seed, max_paths)
    print("Fixed comparison with the same seed completed.", flush=True)
    fixed_independent = fixed(args.seed + 1, max_paths)
    fixed_seed_progress = []
    for paths in args.stages:
        same = fixed_same if paths == max_paths else fixed(args.seed, paths)
        independent = fixed_independent if paths == max_paths else fixed(args.seed + 1, paths)
        cutoff_same = same[args.top_k - 1]["hits"]
        cutoff_independent = independent[args.top_k - 1]["hits"]
        fixed_seed_progress.append({
            "paths_per_ticker": paths,
            "top_k_seed_overlap": len(top(same) & top(independent)),
            "same_seed_cutoff_hit_count": cutoff_same,
            "independent_seed_cutoff_hit_count": cutoff_independent,
            "same_seed_cutoff_ties": sum(row["hits"] == cutoff_same for row in same),
            "independent_seed_cutoff_ties": sum(
                row["hits"] == cutoff_independent for row in independent
            ),
        })
    report = {
        "adaptive_paths": adaptive_paths,
        "fixed_paths": max_paths * len(inputs),
        "status_counts": {status: sum(row.status == status for row in adaptive)
                          for status in ("confirmed", "contender", "eliminated")},
        "adaptive_overlap_same_seed": len(selected & top(fixed_same)),
        "adaptive_overlap_independent_seed": len(selected & top(fixed_independent)),
        "fixed_seed_overlap": len(top(fixed_same) & top(fixed_independent)),
        "fixed_seed_progress": fixed_seed_progress,
        "adaptive": [asdict(candidate) for candidate in adaptive],
        "fixed_same_seed": fixed_same, "fixed_independent_seed": fixed_independent,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "paths_generated_this_run": generated_paths,
    }
    temporary = args.output / "report.json.tmp"
    temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output / "report.json")
    print(f"Wrote {args.output / 'report.json'}.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prices", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="Dedicated shadow directory")
    parser.add_argument("--session", required=True)
    parser.add_argument("--tickers", nargs="+", required=True)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--lookback", type=int, default=256)
    parser.add_argument("--profit-pct", type=float, default=15)
    parser.add_argument("--seed", type=int, default=20261120)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--chunk-size", type=int, default=16)
    parser.add_argument("--stages", nargs="+", type=int, default=[64, 256, 1024, 4096])
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument("--error", type=float, default=.05)
    parser.add_argument("--max-seconds", type=float, default=300)
    parser.add_argument("--prepare-only", action="store_true", help="Validate inputs without forecasting")
    args = parser.parse_args()
    args.tickers = [ticker.upper() for ticker in args.tickers]
    if not all(ticker.isascii() and ticker.replace(".", "").replace("-", "").isalnum()
               for ticker in args.tickers):
        parser.error("Use ordinary ticker symbols")
    if not (1 <= args.chunk_size <= 64 and 1 <= args.threads <= 12
            and 1 <= args.days <= 90 and 1 <= args.lookback <= 512
            and args.profit_pct > 0 and args.max_seconds > 0):
        parser.error("Invalid chunk size, thread count, forecast settings, or time limit")
    if any(n <= 0 or n > 4096 or n % args.chunk_size for n in args.stages):
        parser.error("Stages must be positive multiples of chunk size up to 4096")
    if (args.stages != sorted(set(args.stages)) or len(set(args.tickers)) != len(args.tickers)
            or not 1 <= args.top_k <= len(args.tickers) or not 0 < args.error < 1):
        parser.error("Use increasing stages, unique tickers, and valid top-k and error limits")
    try:
        sample_cohort(args)
    except TimeoutError as exc:
        parser.exit(2, f"{exc}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Interrupted. Saved chunks can be resumed.\n")


if __name__ == "__main__":
    main()
