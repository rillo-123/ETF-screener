"""Freeze genomes selected through 2024 and compare their entries on later prices."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd

from compare_kronos_reinvest_settings import signal_dates
from dslx_compression_backtest import SIGNAL_FIELDS, evaluate_ticker, load_frame, load_json, render_strategies
from kronos_reinvest_backtest import Rules, atomic_csv, atomic_json
from viral_swarm_backtest import replay
from viral_swarm_evolution import evolve, genome_name
from viral_swarm_genomes import DEFAULT_SETTINGS, FOUNDER, load_mutation_settings, matching_rows, parameters
from viral_swarm_hose_backtest import EXPORTS, SwarmRules
from viral_swarm_hose_sensitivity import LOW_RENT


SCREEN = EXPORTS / "backtests/viral-swarm-continuous-five-traits"
TRAINING_END = pd.Timestamp("2024-12-31")
CANDIDATES = 3
FORWARD_SESSIONS = 252


def assess(job, prices, strategies, warmup):
    ticker, days = job
    return evaluate_ticker(ticker, prices, days, strategies, warmup=warmup)


def portfolio_job(job, prices, portfolio, calendar):
    period, label, start, end, folder, rankings = job
    metrics = replay(start, end, prices, folder, rankings, portfolio, calendar=calendar)
    result = load_json(folder / "summary.json")
    return {"period": period, "genome": label, **metrics, "liquidation_date": result["liquidation_date"]}


def discover(features, traits, tickers, prices, days, rules, founders, seeds, chance):
    index_by_ticker = {ticker: i for i, ticker in enumerate(tickers)}
    closes = np.full((len(days), len(tickers)), np.nan)
    for ticker in sorted(set(features.ticker)):
        frame = load_frame(prices / f"{ticker.lower()}_data.parquet")
        aligned = frame.set_index("Date").Close.reindex(days).to_numpy(dtype=float)
        closes[:, index_by_ticker[ticker]] = np.where(np.isfinite(aligned) & (aligned > 0), aligned, np.nan)

    cached_matches = {}

    def eligible(genome):
        if genome not in cached_matches:
            rows = matching_rows(features, genome, traits)
            cached_matches[genome] = {
                pd.Timestamp(day): set(group.ticker.map(index_by_ticker))
                for day, group in rows.groupby("signal_date")
            }
        return cached_matches[genome]

    records = []
    for capacity in rules.host_capacities_to_test:
        for seed in seeds:
            daily, lineage = evolve(days, closes, eligible, capacity, seed, rules, founders, chance, traits)
            assert daily.founders.sum() == founders
            survivors = lineage.loc[lineage.death.isna()]
            for name, group in survivors.groupby("genome"):
                records.append({
                    "capacity": capacity, "seed": seed, "genome": name,
                    "survivors": len(group), "terminal_energy": group.final_energy.sum(),
                })
    if not records:
        raise RuntimeError("Discovery produced no surviving genomes.")
    details = pd.DataFrame(records)
    totals = (details.groupby("genome", as_index=False)
              .agg(survivors=("survivors", "sum"), runs_present=("survivors", "size"),
                   terminal_energy=("terminal_energy", "sum"))
              .sort_values(["survivors", "runs_present", "terminal_energy", "genome"],
                           ascending=[False, False, False, True]))
    return details, totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screen", type=Path, default=SCREEN)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("Use at least one worker.")
    screen_path = args.screen.resolve()
    output = args.output.resolve()
    screen = load_json(screen_path / "genome-features.json")
    settings, traits = load_mutation_settings(DEFAULT_SETTINGS)
    if traits != screen["traits"]:
        parser.error("The configured mutation steps must match the saved DSLX screen.")
    control = Path(screen["control"])
    reference = load_json(control / "manifest.json")
    portfolio = Rules(**reference["portfolio"])
    rules = replace(SwarmRules(**reference["swarm"]), attached_rent_per_session=LOW_RENT)
    prices = Path(screen["prices"])
    calendar = load_frame(prices / f"{screen['calendar_symbol'].lower()}_data.parquet").Date
    start, end = pd.Timestamp(screen["from"]), pd.Timestamp(screen["through"])
    if not start < TRAINING_END < end:
        parser.error("The screen must span the discovery and evaluation periods.")
    training_days = pd.DatetimeIndex(calendar[calendar.between(start, TRAINING_END)])
    raw_features = pd.read_csv(screen_path / "genome-features.csv", keep_default_na=False, float_precision="round_trip")
    training = raw_features[raw_features.signal_date.le(TRAINING_END.date().isoformat())]
    training = training[training.signal_date.ge(start.date().isoformat())]

    print(f"Discovering candidates using {len(training_days):,} sessions through {TRAINING_END.date()}", flush=True)
    details, totals = discover(
        training, traits, screen["tickers"], prices, training_days, rules, reference["founders"],
        reference["seeds"], settings["mutation_probability"],
    )
    founder = genome_name(FOUNDER)
    chosen = totals.loc[totals.genome.ne(founder)].head(CANDIDATES)
    if chosen.empty:
        raise RuntimeError("Discovery produced no surviving changed genome.")
    genome_params = {name: parameters(tuple(map(int, name[1:])), traits) for name in chosen.genome}
    strategies = {label: (params, source) for label, params, source in render_strategies(genome_params)}
    if strategies["baseline"][1] != (control / "baseline.dslx").read_text(encoding="utf-8"):
        parser.error("The original DSLX must match the frozen founder.")

    output.mkdir(parents=True)
    folder = output / "strategies"
    folder.mkdir()
    for label, (_, source) in strategies.items():
        (folder / f"{label}.dslx").write_text(source, encoding="utf-8")
    totals["selected_for_holdout"] = totals.genome.isin(chosen.genome)
    atomic_csv(output / "discovery-genomes.csv", totals, index=False)
    atomic_csv(output / "discovery-by-run.csv", details, index=False)
    holdout_start = TRAINING_END + pd.Timedelta(days=1)
    windows = {
        "2025-2026": (holdout_start, end),
        "2025": (holdout_start, pd.Timestamp("2025-12-31")),
        "2026": (pd.Timestamp("2026-01-01"), end),
    }
    frozen = datetime.now(timezone.utc)
    atomic_json(output / "protocol.json", {
        "frozen_at": frozen.isoformat(),
        "screen": str(screen_path),
        "selection_window": [start.date().isoformat(), TRAINING_END.date().isoformat()],
        "selection_rule": "Top three changed genomes by total live residents at cutoff, then surviving runs, then terminal energy, then genome ID.",
        "founder": founder, "selected": genome_params,
        "operating_rules": reference["portfolio"], "calendar_symbol": screen["calendar_symbol"],
        "historical_evaluation_windows": {
            name: [start.date().isoformat(), end.date().isoformat()] for name, (start, end) in windows.items()
        },
        "forward_evaluation": {
            "first_session": "First trading session strictly after the freeze date and the current data cutoff.",
            "after": max(frozen.date(), end.date()).isoformat(),
            "number_of_trading_sessions": FORWARD_SESSIONS,
            "rules": "Use the frozen DSLX files and operating rules. Evaluate the original and every selected genome.",
        },
    })
    print(f"Frozen before portfolio evaluation: {', '.join(chosen.genome)}", flush=True)

    signal_days = {day for window in windows.values() for day in signal_dates(calendar.tolist(), *window)}
    signal_keys = {day.date().isoformat() for day in signal_days}
    features = raw_features.loc[raw_features.signal_date.isin(signal_keys)]
    genome_ids = {"baseline": FOUNDER, **{name: tuple(map(int, name[1:])) for name in chosen.genome}}
    possible = pd.concat(
        [matching_rows(features, encoded, traits)[["ticker", "signal_date"]].assign(variant=label)
         for label, encoded in genome_ids.items()], ignore_index=True,
    ).drop_duplicates()
    jobs = [(ticker, pd.DatetimeIndex(group.signal_date.unique()).sort_values())
            for ticker, group in possible.groupby("ticker")]
    evaluate = partial(assess, prices=prices, strategies=strategies,
                       warmup=reference["dslx_warmup_sessions"])
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = [row for result in pool.map(evaluate, jobs, chunksize=4) for row in result]
    signals = pd.DataFrame(rows, columns=SIGNAL_FIELDS).sort_values(
        ["variant", "signal_date", "median_turnover", "ticker"], ascending=[True, True, False, True],
    )
    key_columns = ["variant", "signal_date", "ticker"]
    observed = set(signals[key_columns].itertuples(index=False, name=None))
    expected = set(possible[key_columns].itertuples(index=False, name=None))
    if observed != expected:
        raise RuntimeError(f"Cached and direct DSLX signals differ on {len(observed ^ expected)} ticker-days.")
    atomic_csv(output / "signals.csv", signals, index=False)
    print(f"Verified {len(observed):,} evaluation signals with the direct DSLX interpreter.", flush=True)

    calls = []
    for period, (start, end) in windows.items():
        for label in strategies:
            ranked = {pd.Timestamp(day): group for day, group in
                      signals.loc[signals.variant.eq(label)].groupby("signal_date")}
            calls.append((period, label, start, end, output / "runs" / period / label, ranked))
    execute = partial(portfolio_job, prices=prices, portfolio=portfolio, calendar=calendar)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results = pd.DataFrame(list(pool.map(execute, calls)))
    baseline = results.loc[results.genome.eq("baseline")].set_index("period")
    results["return_vs_founder_pp"] = results.return_pct - results.period.map(baseline.return_pct)
    atomic_csv(output / "comparison.csv", results, index=False, float_format="%.6f")
    print(results.to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
