"""Replay the Swarm experiment on the application's SQLite price store."""

from datetime import date
from pathlib import Path
import json

import numpy as np
import pandas as pd

from ETF_screener.continuous_runner import NASDAQ_STOCK_LIST, UNIVERSE_FILES, _metadata_tickers
from ETF_screener.database import read_ohlcv
from ETF_screener.swarm import (
    FEATURES, FOUNDER, FOUNDERS, HOSE_SETTINGS, MUTATION_SETTINGS, TRAIT_NAMES,
    SwarmRules, evolve, feature_rows, genome_name, load_mutation_settings,
    matching_rows, parameters, render_strategies,
)


def run_swarm_backtest(
    db_path: Path, start: date, end: date | None, *, seed: int, capacity: int,
    rent: float | None = None,
) -> dict:
    calendar = read_ohlcv(db_path, "AAPL")["Date"]
    start_day = pd.Timestamp(start)
    end_day = pd.Timestamp(end) if end else calendar.max()
    if end and end < start:
        raise ValueError("The end date must be on or after the start date.")
    days = pd.DatetimeIndex(calendar[calendar.between(start_day, end_day)])
    if len(days) < FOUNDERS:
        raise ValueError(f"Choose a range with at least {FOUNDERS} Nasdaq trading sessions.")

    settings, traits = load_mutation_settings(MUTATION_SETTINGS)
    rule_settings = json.loads(HOSE_SETTINGS.read_text(encoding="utf-8"))
    if rent is not None:
        rule_settings["attached_rent_per_session"] = rent
    rules = SwarmRules(**rule_settings)
    rules.validate()
    if capacity not in rules.host_capacities_to_test:
        raise ValueError("Choose a host capacity configured for the Swarm backtest.")

    stock_list = NASDAQ_STOCK_LIST if NASDAQ_STOCK_LIST.is_file() else UNIVERSE_FILES["nasdaq"]
    tickers = sorted(_metadata_tickers(stock_list, nasdaq_equities_only=stock_list != NASDAQ_STOCK_LIST))
    if not tickers:
        raise ValueError("The Nasdaq stock catalogue is empty.")
    ticker_index = {ticker: index for index, ticker in enumerate(tickers)}
    minima = parameters((0,) * len(TRAIT_NAMES), traits)
    scan = max(traits["scan_sessions"])
    _, (_, _, source) = render_strategies({"loose": {**minima, "scan_sessions": scan}})

    # Include the previous session when collecting entries, just as the
    # research replay does. Indicators still see each ticker's earlier bars.
    preceding = calendar[calendar < days[0]].tail(1)
    signal_days = pd.DatetimeIndex(preceding).append(days)
    closes = np.full((len(days), len(tickers)), np.nan)
    rows = []
    for ticker, column in ticker_index.items():
        frame = read_ohlcv(db_path, ticker).dropna(subset=["Date", "Open", "High", "Low", "Close"])
        frame = frame.loc[frame.Date <= end_day].reset_index(drop=True)
        aligned = frame.set_index("Date").Close.reindex(days).to_numpy(dtype=float)
        valid = np.isfinite(aligned) & (aligned > 0)
        closes[valid, column] = aligned[valid]
        if valid.any():
            rows.extend(feature_rows(ticker, frame, signal_days, source, 69, minima, scan))
    coverage = np.isfinite(closes)
    if not coverage.any():
        raise ValueError("There are no Nasdaq stock prices in the selected range.")

    features = pd.DataFrame(rows, columns=FEATURES)
    matches = {}

    def eligible(genome):
        if genome not in matches:
            matching = matching_rows(features, genome, traits)
            matches[genome] = {
                pd.Timestamp(day): set(group.ticker.map(ticker_index))
                for day, group in matching.groupby("signal_date")
            }
        return matches[genome]

    outcomes = {}
    for mode, mutation in (("fixed", 0), ("mutation", settings["mutation_probability"])):
        daily, lineage = evolve(days, closes, eligible, capacity, seed, rules, FOUNDERS, mutation, traits)
        survivors = lineage.loc[lineage.death.isna()]
        ranked = (survivors.groupby("genome").final_energy.agg(["size", "sum"])
                  .sort_values(["size", "sum"], ascending=False))
        genomes = [
            {"id": name, "residents": int(row["size"]), "energy": float(row["sum"]),
             "dna": parameters(tuple(map(int, name[1:])), traits)}
            for name, row in ranked.iterrows()
        ]
        outcomes[mode] = {
            "births": int(daily.births.sum()),
            "residents": len(survivors),
            "descendants": int(survivors.generation.gt(0).sum()),
            "hosts": int(daily.distinct_hosts.iloc[-1]),
            "deepest_generation": int(lineage.generation.max()),
            "genomes": genomes,
            "population": daily.population.tolist(),
        }

    yearly_coverage = []
    for year in days.year.unique():
        bars = coverage[days.year == year]
        yearly_coverage.append({"year": int(year), "sessions": len(bars),
                                "with_any": int(bars.any(axis=0).sum()),
                                "with_all": int(bars.all(axis=0).sum())})
    return {
        "days": days.strftime("%Y-%m-%d").tolist(),
        "founders": FOUNDERS,
        "founder_genome": genome_name(FOUNDER),
        "founder_dna": parameters(FOUNDER, traits),
        "mutation_probability": settings["mutation_probability"],
        "mutation_factors": settings["mutation_factors"],
        "rent": rules.attached_rent_per_session,
        "capacity": capacity,
        "seed": seed,
        "coverage": yearly_coverage,
        "outcomes": outcomes,
    }
