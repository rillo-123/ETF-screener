"""Research Kronos target-touch scores against realized outcomes and DSLX.

The raw path fraction is a model score, not a calibrated probability. This
script never sends Kronos output into the live screener or trading runner.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import torch
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "kronos" / "source"
MODELS = ROOT / "data" / "kronos" / "models"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(SOURCE))

from ETF_screener.config_loader import sqlite_price_database  # noqa: E402
from ETF_screener.dslx import DSLXProgramInterpreter  # noqa: E402
from ETF_screener.kronos_candidates import (  # noqa: E402
    CATALOGUES,
    TICKER_RE,
    _eligible_catalogue_entry,
    candidate_metrics,
    scan_candidates,
)
from ETF_screener.kronos_forecast_cache import ForecastCache  # noqa: E402
from ETF_screener.kronos_history import RUN_ROOTS, sync_history  # noqa: E402
from ETF_screener.kronos_run_archive import archive_and_remove  # noqa: E402
from ETF_screener.kronos_valuation import enrich_score  # noqa: E402
from ETF_screener.kronos_outcomes import (  # noqa: E402
    realized_outcome,
    score_path_summaries,
    summarize_paths,
)

if TYPE_CHECKING:
    from model import KronosPredictor

PRICE_COLUMNS = ("Open", "High", "Low", "Close")
CALIBRATION_METHOD_VERSION = 3


def load_frame(path: Path, *, database_ticker: str | None = None) -> pd.DataFrame:
    if database_ticker is None and path.name.endswith("_data.parquet"):
        database = sqlite_price_database(path.parent)
        if database is not None:
            path, database_ticker = database, path.name.removesuffix("_data.parquet")
    if database_ticker is None:
        frame = pd.read_parquet(path)
    else:
        from ETF_screener.database import read_ohlcv

        frame = read_ohlcv(path, database_ticker)
    required = ("Date", *PRICE_COLUMNS)
    missing = [column for column in required if column not in frame]
    if missing:
        raise ValueError(f"{path}: missing {missing}")
    frame = frame.copy()
    frame["Date"] = pd.to_datetime(frame["Date"])
    frame = frame.dropna(subset=list(required)).sort_values("Date")
    frame = frame.drop_duplicates("Date", keep="last").reset_index(drop=True)
    if "Volume" not in frame:
        frame["Volume"] = 0.0
    frame["Volume"] = frame["Volume"].fillna(0.0)
    return frame


def input_candles(snapshot: pd.DataFrame, lookback: int) -> pd.DataFrame:
    candles = snapshot.tail(lookback).copy()
    candles = candles.rename(
        columns={column: column.lower() for column in PRICE_COLUMNS}
    )
    candles = candles.rename(columns={"Volume": "volume"})
    candles["amount"] = candles["volume"] * candles["close"]
    return candles[["open", "high", "low", "close", "volume", "amount"]].reset_index(
        drop=True
    )


def dslx_match(
    interpreter: DSLXProgramInterpreter | None, ticker: str, snapshot: pd.DataFrame
) -> bool | None:
    if interpreter is None:
        return None
    selected = {ticker: snapshot}
    universes = {f"universe.{name}": selected for name in ("nasdaq", "sweden", "xetra")}
    shown = interpreter.run(selected=selected, universes=universes)
    return any(matches for matches in shown.values())


def forecast_paths(
    predictor: KronosPredictor,
    candles: pd.DataFrame,
    x_dates: pd.Series,
    future_dates: pd.Series,
    *,
    days: int,
    paths: int,
    seed: int,
) -> np.ndarray:
    # predict_batch returns each batch member separately. In contrast,
    # predict(sample_count=N) averages N paths before returning them.
    torch.manual_seed(seed)
    forecasts = predictor.predict_batch(
        df_list=[candles] * paths,
        x_timestamp_list=[x_dates] * paths,
        y_timestamp_list=[future_dates] * paths,
        pred_len=days,
        sample_count=1,
        verbose=False,
    )
    return summarize_paths(forecasts)


def forecast_environment(device: str) -> bytes:
    digest = hashlib.sha256(f"{device}:{torch.__version__}".encode())
    digest.update(Path(__file__).read_bytes())
    for file in sorted((SOURCE / "model").glob("*.py")):
        digest.update(file.read_bytes())
    for directory in ("Kronos-small", "Kronos-Tokenizer-base"):
        for file in sorted((MODELS / directory).glob("*")):
            if file.is_file() and file.suffix in {".safetensors", ".bin", ".json"}:
                stat = file.stat()
                digest.update(
                    f"{directory}/{file.name}:{stat.st_size}:{stat.st_mtime_ns}".encode()
                )
    return digest.digest()


def forecast_key(environment, candles, x_dates, future_dates, days, paths, seed) -> str:
    digest = hashlib.sha256(environment)
    digest.update(f"{days}:{paths}:{seed}".encode())
    digest.update(candles.to_numpy(dtype="<f8").tobytes())
    for dates in (x_dates, future_dates):
        digest.update(dates.to_numpy(dtype="datetime64[ns]").tobytes())
    return digest.hexdigest()


def load_predictor(device: str) -> KronosPredictor:
    if not SOURCE.is_dir():
        raise FileNotFoundError(f"Kronos source missing: {SOURCE}")
    from model import Kronos, KronosPredictor, KronosTokenizer

    tokenizer = KronosTokenizer.from_pretrained(str(MODELS / "Kronos-Tokenizer-base"))
    model = Kronos.from_pretrained(str(MODELS / "Kronos-small"))
    if device == "auto":
        device = "cuda:0" if torch.cuda.is_available() else "cpu"
    print(f"Kronos device: {device}", flush=True)
    return KronosPredictor(model, tokenizer, device=device, max_context=512)


def candidate_indexes(frame: pd.DataFrame, args: argparse.Namespace) -> list[int]:
    dates = frame.Date
    eligible = np.flatnonzero(
        (dates >= pd.Timestamp(args.start))
        & (dates <= pd.Timestamp(args.end))
        & (np.arange(len(frame)) >= args.lookback - 1)
    )
    if args.mode == "score":
        return [int(eligible[-1])] if len(eligible) else []
    return [int(index) for index in eligible[:: args.step]]


def historical_universe_snapshots(args: argparse.Namespace) -> list[tuple]:
    """Select each backtest cohort using only prices known on its signal date."""
    catalogue = json.loads((ROOT / "config" / CATALOGUES[args.universe]).read_text())
    database = sqlite_price_database(args.prices)
    frames = {}
    for ticker, item in catalogue.items():
        symbol = str(ticker).upper()
        if not TICKER_RE.fullmatch(symbol) or not _eligible_catalogue_entry(
            args.universe, item
        ):
            continue
        path = args.prices / f"{symbol.lower()}_data.parquet"
        if database is not None or path.is_file():
            try:
                frame = load_frame(path)
                if not frame.empty:
                    frames[symbol] = frame
            except (OSError, ValueError, KeyError, TypeError):
                continue
    print(f"Loaded {len(frames)} local histories for dated selection", flush=True)
    work = []
    for date in pd.bdate_range(args.start, args.end, freq=f"{args.step}B"):
        eligible = []
        for ticker, frame in frames.items():
            index = int(frame.Date.searchsorted(date, side="right") - 1)
            if index < 0:
                continue
            if (date - frame.Date.iloc[index]).days > 4:
                continue
            snapshot = frame.iloc[: index + 1]
            metrics, _ = candidate_metrics(
                snapshot,
                lookback=args.lookback,
                min_turnover=args.min_turnover,
                min_price=args.min_price,
                max_price=args.max_price,
                recent_gain_days=args.recent_gain_days,
                min_recent_gain_pct=args.min_recent_gain_pct,
                min_volume_ratio=args.min_volume_ratio,
                max_drawdown_pct=args.max_drawdown_pct,
                min_20d_return_pct=args.min_20d_return_pct,
                max_20d_return_pct=args.max_20d_return_pct,
                min_range_pct=args.min_range_pct,
            )
            if metrics is not None:
                eligible.append((ticker, frame, index, metrics))
        eligible.sort(
            key=lambda row: (
                -row[3]["volume_ratio"],
                -row[3]["median_turnover"],
                row[0],
            )
        )
        chosen = eligible[: args.max_stocks]
        work.extend(chosen)
        print(
            f"{date.date()}: {len(chosen)} selected of {len(eligible)} eligible",
            flush=True,
        )
    return work


def calibrated_probability(raw_score: float, calibration: dict) -> float:
    bucket = int(np.searchsorted(calibration["edges"], raw_score, side="right"))
    return float(
        calibration["bucket_rates"].get(str(bucket), calibration["global_rate"])
    )


def probability_interval(raw_score: float, calibration: dict) -> tuple[float, float]:
    bucket = int(np.searchsorted(calibration["edges"], raw_score, side="right"))
    low, high = calibration["bucket_intervals"].get(
        str(bucket), calibration["global_interval"]
    )
    return float(low), float(high)


def date_bootstrap_interval(rows: pd.DataFrame, seed: int) -> list[float]:
    """Resample entire signal dates to retain same-day ticker dependence."""
    by_date = rows.groupby("signal_date").hit.agg(["sum", "count"])
    hits = by_date["sum"].to_numpy(dtype=float)
    counts = by_date["count"].to_numpy(dtype=float)
    rng = np.random.default_rng(seed)
    samples = rng.integers(0, len(by_date), size=(1000, len(by_date)))
    rates = (hits[samples].sum(axis=1) + 1) / (counts[samples].sum(axis=1) + 2)
    return [float(x) for x in np.quantile(rates, [0.025, 0.975])]


def calibration_and_comparison(rows: pd.DataFrame, top_k: int) -> dict:
    complete = rows[rows.complete].sort_values("signal_date").copy()
    if complete.empty:
        return {"complete": 0, "note": "No completed outcomes yet"}
    dates = sorted(complete.signal_date.unique())
    split_date = dates[max(1, int(len(dates) * 0.7))] if len(dates) > 1 else None
    test = (
        complete[complete.signal_date >= split_date].copy()
        if split_date
        else complete.iloc[0:0].copy()
    )
    train = (
        complete[complete.deadline < split_date].copy()
        if split_date
        else complete.iloc[0:0].copy()
    )
    summary = {
        "complete": len(complete),
        "train": len(train),
        "test": len(test),
        "split_date": split_date,
        "overall_hit_rate": float(complete.hit.mean()),
        "holdout_hit_rate": float(test.hit.mean()) if len(test) else None,
        "holdout_rate_interval": (
            date_bootstrap_interval(test, 20261123) if len(test) else None
        ),
        "holdout_dates": int(test.signal_date.nunique()),
        "raw_brier_test": (
            float(np.mean((test.raw_score - test.hit) ** 2)) if len(test) else None
        ),
        "calibrated_brier_test": None,
        "comparisons": {},
    }
    # Quantile buckets are deliberately simple and require enough independent
    # observations. Sparse research runs retain raw scores only.
    if (
        len(train) >= 100
        and train.signal_date.nunique() >= 8
        and train.hit.sum() >= 20
        and (len(train) - train.hit.sum()) >= 20
        and train.raw_score.nunique() >= 4
        and len(test) >= 30
        and test.signal_date.nunique() >= 6
    ):
        edges = np.unique(np.quantile(train.raw_score, [0.25, 0.5, 0.75]))
        train_bucket = np.searchsorted(edges, train.raw_score, side="right")
        test_bucket = np.searchsorted(edges, test.raw_score, side="right")
        rates = {
            int(bucket): float((group.hit.sum() + 1) / (len(group) + 2))
            for bucket, group in train.groupby(train_bucket)
        }
        bucket_counts = {
            int(bucket): [int(group.hit.sum()), len(group)]
            for bucket, group in train.groupby(train_bucket)
        }
        bucket_intervals = {
            int(bucket): date_bootstrap_interval(group, 20261122 + int(bucket))
            for bucket, group in train.groupby(train_bucket)
        }
        global_rate = float((train.hit.sum() + 1) / (len(train) + 2))
        test["calibrated_score"] = [
            rates.get(int(bucket), global_rate) for bucket in test_bucket
        ]
        summary["calibrated_brier_test"] = float(
            np.mean((test.calibrated_score - test.hit) ** 2)
        )
        summary["holdout_buckets"] = {
            str(int(bucket)): {
                "n": len(group),
                "observed_hit_rate": float(group.hit.mean()),
                "estimated_probability": rates.get(int(bucket), global_rate),
            }
            for bucket, group in test.groupby(test_bucket)
        }
        summary["baseline_brier_test"] = float(np.mean((global_rate - test.hit) ** 2))
        summary["calibration"] = {
            "edges": edges.tolist(),
            "bucket_rates": rates,
            "bucket_counts": bucket_counts,
            "bucket_intervals": bucket_intervals,
            "global_interval": date_bootstrap_interval(train, 20261122),
            "global_rate": global_rate,
            "training_hits": int(train.hit.sum()),
            "training_rows": len(train),
            "training_deadline_max": str(train.deadline.max()),
            "validation_rows": len(test),
        }
        summary["calibration_eligible"] = (
            summary["calibrated_brier_test"] <= summary["baseline_brier_test"] * 0.95
        )
    if len(test):
        # All three methods are evaluated on the same holdout observations.
        selections = {"kronos": [], "dslx": [], "kronos_within_dslx": []}
        for _, group in test.groupby("signal_date"):
            ranked = group.sort_values(["raw_score", "ticker"], ascending=[False, True])
            selections["kronos"].extend(ranked.head(top_k).hit.tolist())
            if group.dslx_match.notna().any():
                matched = group[group.dslx_match == True]  # noqa: E712
                selections["dslx"].extend(matched.hit.tolist())
                selections["kronos_within_dslx"].extend(
                    matched.sort_values(
                        ["raw_score", "ticker"], ascending=[False, True]
                    )
                    .head(top_k)
                    .hit.tolist()
                )
        summary["comparisons"] = {
            name: {"n": len(hits), "hit_rate": float(np.mean(hits)) if hits else None}
            for name, hits in selections.items()
        }
    return summary


def profit_calibration_and_comparison(rows: pd.DataFrame, top_k: int) -> dict:
    profit_rows = rows.drop(columns=["raw_score", "hit"], errors="ignore").rename(
        columns={"raw_profit_score": "raw_score", "profit_at_deadline": "hit"}
    )
    return calibration_and_comparison(profit_rows, top_k)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("score", "backtest"))
    parser.add_argument("--tickers", nargs="+")
    parser.add_argument("--universe", choices=("nasdaq", "sweden", "xetra"))
    parser.add_argument("--max-stocks", type=int, default=100)
    parser.add_argument("--min-turnover", type=float, default=1_000_000.0)
    parser.add_argument("--min-price", type=float, default=5.0)
    parser.add_argument("--max-price", type=float)
    parser.add_argument("--recent-gain-days", type=int)
    parser.add_argument("--min-recent-gain-pct", type=float)
    parser.add_argument("--min-volume-ratio", type=float, default=1.0)
    parser.add_argument("--max-drawdown-pct", type=float, default=25.0)
    parser.add_argument("--min-20d-return-pct", type=float, default=0.0)
    parser.add_argument("--max-20d-return-pct", type=float)
    parser.add_argument("--min-range-pct", type=float, default=2.0)
    parser.add_argument("--start", default="2025-01-01")
    parser.add_argument("--end", default=str(pd.Timestamp.today().date()))
    parser.add_argument("--profit-pct", type=float, default=25.0)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--paths", type=int, default=16)
    parser.add_argument("--lookback", type=int, default=256)
    parser.add_argument("--step", type=int, default=30)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--seed", type=int, default=20261120)
    parser.add_argument("--device", choices=("auto", "cpu", "cuda:0"), default="auto")
    parser.add_argument("--dslx", type=Path)
    parser.add_argument("--calibration-summary", type=Path)
    parser.add_argument("--benchmark-summary", type=Path)
    parser.add_argument("--reuse-observations", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prices", type=Path, default=ROOT / "data" / "parquet")
    parser.add_argument("--price-db", type=Path, help="Read prices from SQLite for an explicit ticker score")
    parser.add_argument(
        "--forecast-cache", type=Path, default=MODELS.parent / "forecast-cache.sqlite3"
    )
    args = parser.parse_args()
    if args.mode == "score" and sys.platform == "linux":
        import fcntl

        score_lock_path = ROOT / "logs/kronos-score.lock"
        score_lock_path.parent.mkdir(parents=True, exist_ok=True)
        score_lock = score_lock_path.open("a+b")
        try:
            fcntl.flock(score_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Waiting for the current Kronos score to finish.", flush=True)
            fcntl.flock(score_lock, fcntl.LOCK_EX)
    if args.profit_pct <= 0 or args.days < 1 or args.paths < 1 or args.step < 1:
        parser.error("profit-pct, days, paths, and step must be positive")
    if not 1 <= args.max_stocks <= 500 or args.min_turnover < 0 or args.min_price <= 0:
        parser.error(
            "max-stocks must be 1–500; min-turnover and min-price must be valid"
        )
    if args.max_price is not None and args.max_price <= args.min_price:
        parser.error("max-price must exceed min-price")
    if (args.recent_gain_days is None) != (args.min_recent_gain_pct is None):
        parser.error("recent-gain-days and min-recent-gain-pct must be set together")
    if args.recent_gain_days is not None and not 1 <= args.recent_gain_days <= 512:
        parser.error("recent-gain-days must be 1–512")
    if not 0 <= args.min_volume_ratio <= 10 or not 0 <= args.max_drawdown_pct <= 100:
        parser.error("min-volume-ratio must be 0–10 and max-drawdown-pct 0–100")
    if not 0 <= args.min_20d_return_pct <= 100:
        parser.error("min-20d-return-pct must be 0–100")
    if args.max_20d_return_pct is not None and not (
        args.min_20d_return_pct < args.max_20d_return_pct <= 1000
    ):
        parser.error("max-20d-return-pct must exceed the minimum and be at most 1000")
    if not 0 <= args.min_range_pct <= 100:
        parser.error("min-range-pct must be 0–100")
    if not 2 <= args.lookback <= 512:
        parser.error("lookback must be between 2 and 512")
    if args.output.exists():
        parser.error(f"output already exists: {args.output}")
    if not args.tickers and not args.universe and not args.reuse_observations:
        parser.error("provide --tickers, --universe, or --reuse-observations")
    if args.tickers and args.universe:
        parser.error("choose either --tickers or --universe")
    if args.reuse_observations and args.mode != "backtest":
        parser.error("--reuse-observations applies only to backtest")
    if args.price_db is not None and (args.mode != "score" or not args.tickers):
        parser.error("--price-db requires score mode with --tickers")
    interpreter = (
        DSLXProgramInterpreter(args.dslx.read_text(encoding="utf-8-sig"))
        if args.dslx
        else None
    )
    rows = []
    reused_forecasts = 0
    selection = None
    candidate_details = {}
    if args.reuse_observations:
        source_summary = json.loads(
            (args.reuse_observations.parent / "summary.json").read_text(
                encoding="utf-8"
            )
        )
        source_parameters = source_summary["parameters"]
        for key in ("profit_pct", "days", "paths", "lookback"):
            if getattr(args, key) != source_parameters[key]:
                parser.error(
                    f"--{key.replace('_', '-')} must match reused observations"
                )
        original = pd.read_csv(args.reuse_observations)
        for ticker, group in original.groupby("ticker"):
            frame = load_frame(args.prices / f"{ticker.lower()}_data.parquet")
            for row in group.to_dict("records"):
                signal_date = pd.Timestamp(row["signal_date"])
                signal_index = int(frame.Date.searchsorted(signal_date))
                if (
                    signal_index >= len(frame)
                    or frame.Date.iloc[signal_index] != signal_date
                ):
                    raise ValueError(
                        f"{ticker}: missing historical signal date {signal_date}"
                    )
                snapshot = frame.iloc[: signal_index + 1]
                if source_parameters.get("universe"):
                    metrics, _ = candidate_metrics(
                        snapshot,
                        lookback=args.lookback,
                        min_turnover=args.min_turnover,
                        min_price=args.min_price,
                        max_price=args.max_price,
                        recent_gain_days=args.recent_gain_days,
                        min_recent_gain_pct=args.min_recent_gain_pct,
                        min_volume_ratio=args.min_volume_ratio,
                        max_drawdown_pct=args.max_drawdown_pct,
                        min_20d_return_pct=args.min_20d_return_pct,
                        max_20d_return_pct=args.max_20d_return_pct,
                        min_range_pct=args.min_range_pct,
                    )
                    if metrics is None:
                        continue
                row["dslx_match"] = dslx_match(interpreter, ticker, snapshot)
                row.update(
                    realized_outcome(frame, signal_index, args.profit_pct, args.days)
                )
                rows.append(row)
    else:
        historical_work = (
            historical_universe_snapshots(args)
            if args.universe and args.mode == "backtest"
            else None
        )
        if args.universe and args.mode == "score":
            print(f"Scanning local {args.universe} histories…", flush=True)
            candidates, selection = scan_candidates(
                args.universe,
                args.prices,
                ROOT / "config",
                lookback=args.lookback,
                max_stocks=args.max_stocks,
                min_turnover=args.min_turnover,
                min_price=args.min_price,
                max_price=args.max_price,
                recent_gain_days=args.recent_gain_days,
                min_recent_gain_pct=args.min_recent_gain_pct,
                min_volume_ratio=args.min_volume_ratio,
                max_drawdown_pct=args.max_drawdown_pct,
                min_20d_return_pct=args.min_20d_return_pct,
                max_20d_return_pct=args.max_20d_return_pct,
                min_range_pct=args.min_range_pct,
                on_progress=lambda done, total: print(
                    f"KRONOS_PROGRESS screening {done}/{total}", flush=True
                ),
            )
            args.tickers = [candidate["ticker"] for candidate in candidates]
            candidate_details = {
                candidate["ticker"]: candidate for candidate in candidates
            }
            print(
                f"Selected {len(candidates)} of {selection['eligible_count']} eligible stocks",
                flush=True,
            )
        cache = None
        predictor = None
        device = args.device
        if args.mode == "score":
            print("KRONOS_PROGRESS loading", flush=True)
            if device == "auto":
                device = "cuda:0" if torch.cuda.is_available() else "cpu"
            try:
                environment = forecast_environment(device)
                cache = ForecastCache(args.forecast_cache)
            except (OSError, sqlite3.Error) as exc:
                print(f"Forecast cache unavailable: {exc}", flush=True)
        if historical_work is None:
            work = []
            for ticker in args.tickers:
                if args.price_db is None:
                    frame = load_frame(args.prices / f"{ticker.lower()}_data.parquet")
                else:
                    frame = load_frame(args.price_db, database_ticker=ticker)
                work.extend(
                    (ticker, frame, index, candidate_details.get(ticker.upper()))
                    for index in candidate_indexes(frame, args)
                )
        else:
            work = historical_work
        if args.mode == "score":
            print(f"KRONOS_PROGRESS scoring 0/{len(work)}", flush=True)
        for ticker, frame, index, details in work:
            snapshot = frame.iloc[: index + 1]
            actual_future = frame.Date.iloc[index + 1 : index + 1 + args.days]
            if len(actual_future) == args.days:
                future_dates = actual_future
            elif args.mode == "score":
                future_dates = pd.Series(
                    pd.bdate_range(
                        frame.Date.iloc[index] + pd.Timedelta(days=1),
                        periods=args.days,
                    )
                )
            else:
                continue
            outcome = realized_outcome(frame, index, args.profit_pct, args.days)
            candles = input_candles(snapshot, args.lookback)
            x_dates = snapshot.Date.tail(len(candles)).reset_index(drop=True)
            future_dates = future_dates.reset_index(drop=True)
            seed = args.seed + len(rows) * args.paths
            if args.mode == "score":
                identity = f"{args.seed}:{ticker.upper()}:{x_dates.iloc[-1]}"
                seed = int.from_bytes(
                    hashlib.sha256(identity.encode()).digest()[:8], "little"
                )
            prices = None
            if cache is not None:
                key = forecast_key(
                    environment,
                    candles,
                    x_dates,
                    future_dates,
                    args.days,
                    args.paths,
                    seed,
                )
                try:
                    prices = cache.get(key, args.paths)
                except sqlite3.Error as exc:
                    print(f"Forecast cache unavailable: {exc}", flush=True)
                    cache = None
            if prices is None:
                if predictor is None:
                    predictor = load_predictor(device)
                prices = forecast_paths(
                    predictor,
                    candles,
                    x_dates,
                    future_dates,
                    days=args.days,
                    paths=args.paths,
                    seed=seed,
                )
                if cache is not None:
                    try:
                        cache.put(key, prices)
                    except sqlite3.Error as exc:
                        print(f"Forecast cache unavailable: {exc}", flush=True)
                        cache = None
            else:
                reused_forecasts += 1
            target_score, profit_score = score_path_summaries(prices, args.profit_pct)
            row = {
                "ticker": ticker.upper(),
                "signal_date": str(frame.Date.iloc[index].date()),
                "raw_score": target_score,
                "raw_profit_score": profit_score,
                "dslx_match": dslx_match(interpreter, ticker.upper(), snapshot),
                **outcome,
            }
            if details is not None:
                for metric in (
                    "atr_pct",
                    "median_turnover",
                    "volume_ratio",
                    "drawdown_pct",
                    "return_20d_pct",
                    "return_50d_pct",
                    "recent_gain_pct",
                ):
                    if metric in details:
                        row[f"candidate_{metric}"] = details[metric]
            rows.append(row)
            print(
                f"{row['ticker']} {row['signal_date']}: target {row['raw_score']:.3f}, profit {row['raw_profit_score']:.3f}",
                flush=True,
            )
            if args.mode == "score":
                print(f"KRONOS_PROGRESS scoring {len(rows)}/{len(work)}", flush=True)
    if args.mode == "score":
        print("KRONOS_PROGRESS saving", flush=True)
    result = pd.DataFrame(rows)
    if args.mode == "score" and result.empty:
        result = pd.DataFrame(columns=[
            "rank", "ticker", "signal_date", "raw_score", "raw_profit_score",
            "dslx_match", "candidate_atr_pct", "candidate_median_turnover",
            "candidate_volume_ratio", "candidate_drawdown_pct",
            "candidate_return_20d_pct", "candidate_return_50d_pct",
        ])
    if args.mode == "score" and len(result):
        ranking_score = "raw_score" if args.recent_gain_days is not None else "raw_profit_score"
        secondary_score = "raw_profit_score" if ranking_score == "raw_score" else "raw_score"
        result = result.sort_values(
            [ranking_score, secondary_score, "ticker"], ascending=[False, False, True]
        ).reset_index(drop=True)
        result.insert(
            0,
            "rank",
            result[ranking_score].rank(method="min", ascending=False).astype(int),
        )
        if args.calibration_summary:
            past = json.loads(args.calibration_summary.read_text(encoding="utf-8"))
            if past.get("method_version") != CALIBRATION_METHOD_VERSION:
                parser.error("calibration outcome and data-quality rules are outdated")
            parameters = past["parameters"]
            matched = (
                "profit_pct",
                "days",
                "lookback",
                "paths",
                "universe",
                "max_stocks",
                "min_turnover",
                "min_price",
                "max_price",
                "recent_gain_days",
                "min_recent_gain_pct",
                "min_volume_ratio",
                "max_drawdown_pct",
                "min_20d_return_pct",
                "max_20d_return_pct",
                "min_range_pct",
            )
            if any(parameters.get(key) != getattr(args, key) for key in matched):
                parser.error(
                    "calibration target, model, market, and candidate rules must match"
                )
            profit_past = past.get("profit", {})
            target_ok = bool(past.get("calibration_eligible"))
            profit_ok = bool(profit_past.get("calibration_eligible"))
            if not (target_ok or profit_ok):
                parser.error("calibration summary has no holdout-eligible estimate")
            training_deadlines = [
                item["calibration"]["training_deadline_max"]
                for item, okay in ((past, target_ok), (profit_past, profit_ok))
                if okay
            ]
            if result.signal_date.min() <= max(training_deadlines):
                parser.error(
                    "score date must follow the calibration training deadlines"
                )
            if target_ok:
                result["calibrated_probability"] = [
                    calibrated_probability(score, past["calibration"])
                    for score in result.raw_score
                ]
                intervals = [
                    probability_interval(score, past["calibration"])
                    for score in result.raw_score
                ]
                result["probability_low"] = [bounds[0] for bounds in intervals]
                result["probability_high"] = [bounds[1] for bounds in intervals]
            if profit_ok:
                result["profit_probability"] = [
                    calibrated_probability(score, profit_past["calibration"])
                    for score in result.raw_profit_score
                ]
                intervals = [
                    probability_interval(score, profit_past["calibration"])
                    for score in result.raw_profit_score
                ]
                result["profit_probability_low"] = [bounds[0] for bounds in intervals]
                result["profit_probability_high"] = [bounds[1] for bounds in intervals]
            ranking = (
                "calibrated_probability" if args.recent_gain_days is not None and target_ok
                else "profit_probability" if profit_ok else "calibrated_probability"
            )
            result = result.sort_values(
                [ranking, "raw_profit_score", "ticker"], ascending=[False, False, True]
            ).reset_index(drop=True)
            result["rank"] = (
                result[ranking].rank(method="min", ascending=False).astype(int)
            )
    valuation_snapshot = None
    if args.mode == "score":
        result, valuation_snapshot = enrich_score(result)
    args.output.mkdir(parents=True)
    result.to_csv(args.output / "observations.csv", index=False)
    if valuation_snapshot is not None:
        (args.output / "valuation-snapshot.json").write_text(
            json.dumps(valuation_snapshot, indent=2, default=str) + "\n", encoding="utf-8"
        )
    if args.mode == "backtest":
        summary = calibration_and_comparison(result, args.top_k)
        summary["profit"] = (
            profit_calibration_and_comparison(result, args.top_k)
            if "raw_profit_score" in result
            else {"complete": 0, "note": "Saved paths lack deadline profit scores"}
        )
    else:
        summary = {"scored": len(result), "forecast_cache_hits": reused_forecasts}
    summary["parameters"] = {
        key: str(value) if isinstance(value, Path) else value
        for key, value in vars(args).items()
    }
    if selection is not None:
        summary["candidate_selection"] = selection
    if args.calibration_summary:
        summary["calibration_source"] = str(args.calibration_summary)
        metrics = (
            "train",
            "test",
            "holdout_dates",
            "calibrated_brier_test",
            "baseline_brier_test",
            "holdout_hit_rate",
        )
        if target_ok:
            summary["calibration_validation"] = {key: past.get(key) for key in metrics}
        if profit_ok:
            summary["profit_validation"] = {
                key: profit_past.get(key) for key in metrics
            }
    if args.benchmark_summary:
        benchmark = json.loads(args.benchmark_summary.read_text(encoding="utf-8"))
        profit_benchmark = benchmark.get("profit", {})
        summary["historical_benchmark"] = {
            "source": str(args.benchmark_summary),
            "profit_holdout_rate": profit_benchmark.get("holdout_hit_rate"),
            "profit_holdout_range": profit_benchmark.get("holdout_rate_interval"),
            "target_holdout_rate": benchmark.get("holdout_hit_rate"),
            "holdout_trades": profit_benchmark.get("test"),
            "holdout_dates": profit_benchmark.get("holdout_dates"),
        }
    summary["raw_score_note"] = (
        "Fractions of sampled paths touching the net target or finishing net positive; not calibrated probabilities."
    )
    summary["method_version"] = CALIBRATION_METHOD_VERSION
    (args.output / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    if args.mode == "score" and args.output.resolve().parent in RUN_ROOTS:
        imported, total_rows = sync_history()
        print(
            f"Kronos Parquet history: imported {imported} runs; {total_rows} rows.",
            flush=True,
        )
        if args.output.resolve().parent == RUN_ROOTS[1]:
            archive_and_remove(args.output, RUN_ROOTS[1])
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
