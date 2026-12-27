"""Follow capital, reproduction, and DSLX ancestry in one continuous hose replay."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from dslx_compression_backtest import load_frame, load_json
from ETF_screener.swarm import evolve, genome_name, render_strategies
from kronos_reinvest_backtest import atomic_csv, atomic_json
from viral_swarm_genomes import DEFAULT_SETTINGS, FOUNDER, TRAIT_NAMES, load_mutation_settings, matching_rows, parameters
from viral_swarm_hose_backtest import SwarmRules, run_hose
from viral_swarm_hose_sensitivity import DEFAULT_CONTROL, LOW_RENT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, default=DEFAULT_CONTROL)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    control = args.control.resolve()
    output = args.output.resolve()
    manifest = load_json(control / "manifest.json")
    settings, traits = load_mutation_settings(args.settings)
    screen = load_json(output / "genome-features.json")
    if str(control) != screen["control"] or traits != screen["traits"]:
        parser.error("The cached screen must match the control and the mutation factors.")
    features = pd.read_csv(output / "genome-features.csv", keep_default_na=False, float_precision="round_trip")
    if not screen["extended_history"]:
        original = pd.read_csv(control / "daily-signals.csv", keep_default_na=False)
        founder = matching_rows(features, FOUNDER, traits)
        if set(zip(original.signal_date, original.ticker)) != set(zip(founder.signal_date, founder.ticker)):
            parser.error("Cached founder matches failed verification.")
    tickers = screen["tickers"]
    ticker_index = {ticker: i for i, ticker in enumerate(tickers)}
    prices = Path(screen["prices"])
    calendar = load_frame(prices / f"{screen['calendar_symbol'].lower()}_data.parquet").Date
    start = pd.Timestamp(screen["from"])
    end = pd.Timestamp(screen["through"])
    days = pd.DatetimeIndex(calendar[calendar.between(start, end)])
    closes = np.full((len(days), len(tickers)), np.nan)
    for ticker in sorted(set(features.ticker)):
        frame = load_frame(prices / f"{ticker.lower()}_data.parquet")
        aligned = frame.set_index("Date").Close.reindex(days).to_numpy(dtype=float)
        closes[:, ticker_index[ticker]] = np.where(np.isfinite(aligned) & (aligned > 0), aligned, np.nan)

    cached_matches = {}

    def eligible(genome):
        if genome not in cached_matches:
            rows = matching_rows(features, genome, traits)
            cached_matches[genome] = {
                pd.Timestamp(day): set(group.ticker.map(ticker_index))
                for day, group in rows.groupby("signal_date")
            }
        return cached_matches[genome]

    rules = replace(SwarmRules(**manifest["swarm"]), attached_rent_per_session=LOW_RENT)
    rules.validate()
    founders = manifest["founders"]
    schedule = dict.fromkeys(days[:founders], 1)
    atomic_json(output / "manifest.json", {
        "source": str(control), "from": start.date().isoformat(), "through": end.date().isoformat(),
        "sessions": len(days), "founders": founders, "last_founder_date": days[founders - 1].date().isoformat(),
        "founder_genome": genome_name(FOUNDER), "founder_dna": parameters(FOUNDER, traits),
        "trait_options": traits, "seeds": manifest["seeds"],
        "caps": rules.host_capacities_to_test, "rent": LOW_RENT,
        "mutation_probability_per_birth": settings["mutation_probability"],
        "mutation_factors": settings["mutation_factors"],
        "mutation_step": "One adjacent value of one trait, sampled uniformly among allowed steps.",
        "terminal_genome_ranking": "Living resident count, then their combined final energy.",
    })

    summary, histories, lineages, genomes = [], [], [], []
    for capacity in rules.host_capacities_to_test:
        for seed in manifest["seeds"]:
            for mode, rate in (("fixed", 0), ("mutation", settings["mutation_probability"])):
                daily, lineage = evolve(days, closes, eligible, capacity, seed, rules, founders, rate, traits)
                if mode == "fixed":
                    _, reference = run_hose(days, closes, eligible(FOUNDER), capacity, seed, rules,
                                            founders=founders, founder_schedule=schedule)
                    assert daily.population.tolist() == [row["residents"] for row in reference]
                    assert daily.births.tolist() == [row["births"] for row in reference]
                    assert daily.distinct_hosts.tolist() == [row["distinct_hosts"] for row in reference]
                assert daily.founders.sum() == founders
                assert len(lineage) == founders + daily.births.sum()
                assert (daily.population == daily.population.shift(fill_value=0)
                        + daily.attachments - daily.attached_deaths).all()
                assert (daily.founders + daily.births == daily.attachments + daily.failed_laps).all()
                lineage["ticker"] = lineage.ticker_index.map(dict(enumerate(tickers)))
                survivors = lineage[lineage.death.isna()]
                last = daily.iloc[-1]
                late = daily.iloc[founders:]
                winners = (survivors.groupby("genome").final_energy.agg(["size", "sum"])
                           .sort_values(["size", "sum"], ascending=False))
                best = winners.index[0] if not winners.empty else None
                summary.append({
                    "mode": mode, "capacity": capacity, "seed": seed,
                    "births": int(daily.births.sum()), "post_founder_births": int(late.births.sum()),
                    "post_founder_attachments": int(late.descendant_attachments.sum()),
                    "post_founder_new_hosts": int(late.descendant_new_hosts.sum()),
                    "distinct_hosts": int(last.distinct_hosts), "final_population": len(survivors),
                    "final_descendants": int(survivors.generation.gt(0).sum()),
                    "deepest_generation": int(lineage.generation.max()),
                    "living_genomes": int(last.living_genomes), "top_surviving_genome": best,
                    "top_genome_population": int(winners.iloc[0]["size"]) if best else 0,
                })
                identity = {"mode": mode, "capacity": capacity, "seed": seed}
                for name, group in lineage.groupby("genome"):
                    living = group[group.death.isna()]
                    genomes.append({
                        **identity, "genome": name, **parameters(tuple(map(int, name[1:])), traits),
                        "created": len(group), "attached": int(group.ticker.notna().sum()),
                        "survived": len(living), "terminal_energy": living.final_energy.sum(),
                        "max_generation": int(group.generation.max()),
                    })
                lineages.append(lineage.assign(**identity).drop(columns="ticker_index"))
                histories.append(daily.assign(**identity))
                print(f"{mode}, capacity {capacity}, seed {seed}: {len(survivors)} survivors, "
                      f"{int(late.births.sum())} births after founder arrivals.", flush=True)

    atomic_csv(output / "comparison.csv", pd.DataFrame(summary), index=False)
    atomic_csv(output / "daily.csv", pd.concat(histories, ignore_index=True), index=False)
    atomic_csv(output / "lineages.csv", pd.concat(lineages, ignore_index=True), index=False)
    genome_frame = pd.DataFrame(genomes)
    atomic_csv(output / "genomes.csv", genome_frame, index=False)
    genome_folder = output / "genomes"
    genome_folder.mkdir()
    recorded = {name: parameters(tuple(map(int, name[1:])), traits) for name in sorted(set(genome_frame.genome))}
    for name, _, source in render_strategies(recorded):
        (genome_folder / f"{name}.dslx").write_text(source, encoding="utf-8")


if __name__ == "__main__":
    main()
