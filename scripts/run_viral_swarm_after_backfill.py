"""Start the extended continuous swarm replay after the stock snapshot is ready."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

import pandas as pd

from viral_swarm_genomes import DEFAULT_SETTINGS, load_mutation_settings
from viral_swarm_hose_backtest import EXPORTS, ROOT


BACKFILL = EXPORTS / "backtests/nasdaq-stock-history-2018"
OUTPUT = EXPORTS / "backtests/viral-swarm-continuous-2018"
BACKFILL_UNIT = "etf-nasdaq-stock-history-2018.service"


def wait_for_history(history):
    summary = history / "summary.json"
    retried = False
    print(f"Waiting for {summary}", flush=True)
    while True:
        if summary.exists():
            coverage = json.loads(summary.read_text())
            if (coverage["target_first_year"] == 2018
                    and coverage["traced_stocks"] == coverage["requested_stocks"]
                    and coverage["retryable_errors"] == 0):
                return coverage
        active = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", BACKFILL_UNIT], check=False,
        ).returncode == 0
        if not active:
            # The backfill can finish between checking its summary and service state.
            if summary.exists():
                coverage = json.loads(summary.read_text())
                if (coverage["target_first_year"] == 2018
                        and coverage["traced_stocks"] == coverage["requested_stocks"]
                        and coverage["retryable_errors"] == 0):
                    return coverage
            if retried:
                raise RuntimeError("The resumed backfill still has unresolved download errors.")
            retried = True
            print("Backfill stopped before completion. Resuming from its saved progress.", flush=True)
            with (history / "progress.log").open("a", encoding="utf-8") as log:
                subprocess.run([sys.executable, "-u", str(history / "extend_history.py")],
                               stdout=log, stderr=subprocess.STDOUT, check=True)
            continue
        time.sleep(20)


def write_report(output, coverage):
    manifest = json.loads((output / "manifest.json").read_text())
    comparison = pd.read_csv(output / "comparison.csv")
    genomes = pd.read_csv(output / "genomes.csv")
    daily = pd.read_csv(output / "daily.csv")
    expected = 2 * len(manifest["seeds"]) * len(manifest["caps"])
    populations = daily.groupby(["mode", "capacity", "seed"], sort=False)
    if (len(comparison) != expected or len(populations) != expected
            or not populations.size().eq(manifest["sessions"]).all()
            or not populations.founders.sum().eq(manifest["founders"]).all()
            or not populations.founders.apply(
                lambda arrivals: arrivals.iloc[:manifest["founders"]].eq(1).all()
                and arrivals.iloc[manifest["founders"]:].eq(0).all()
            ).all()):
        raise RuntimeError("The replay output did not reconcile with the configured continuous runs.")
    survivors = int(comparison.final_population.gt(0).sum())
    lines = [
        "# Extended circular-hose swarm replay", "",
        f"The replay covers {manifest['from']} through {manifest['through']} across "
        f"{manifest['sessions']:,} trading sessions. Each run receives {manifest['founders']} founders in total. "
        f"The last founder enters on {manifest['last_founder_date']}. **{survivors} of {expected}** swarms "
        "still had residents at the end.", "",
        "## Swarm outcomes", "",
        "Medians across seeds for each host capacity.", "",
        "| DNA | Capacity | Births after founder arrivals | New hosts reached by descendants after founder arrivals | Final residents | Final descendants |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    columns = ["post_founder_births", "post_founder_new_hosts", "final_population", "final_descendants"]
    for (mode, capacity), group in comparison.groupby(["mode", "capacity"]):
        med = group[columns].median()
        lines.append(f"| {mode.title()} | {capacity} | " + " | ".join(f"{med[key]:g}" for key in columns) + " |")
    founder = manifest.get("founder_genome", "g222")
    mutated = genomes.loc[genomes["mode"].eq("mutation") & genomes.genome.ne(founder)]
    ranked = mutated.groupby("genome")[["survived", "terminal_energy"]].sum().sort_values(
        ["survived", "terminal_energy"], ascending=False)
    leaders = comparison.loc[comparison["mode"].eq("mutation"), "top_surviving_genome"].value_counts()
    lines.extend(["", "## Surviving DNA", ""])
    if len(leaders):
        lines.append("The most common genomes at the end of the runs were "
                     + ", ".join(f"`{name}` in {count}" for name, count in leaders.items()) + ".")
    else:
        lines.append("Every swarm in the mutation treatment went extinct.")
    if not ranked.empty and ranked.iloc[0].survived > 0:
        name = ranked.index[0]
        dna = mutated.loc[mutated.genome.eq(name)].iloc[0]
        traits = [f"{trait} = {dna[trait]:g}" for trait in manifest["founder_dna"]
                  if dna[trait] != manifest["founder_dna"][trait]]
        lines.extend(["", f"The [most common surviving changed DNA](genomes/{name}.dslx) had "
                      f"{int(ranked.iloc[0].survived)} living residents across the mutation runs. "
                      f"Its differences from the founder were {', '.join(traits)}."])
    else:
        lines.extend(["", "No changed genome had a living resident at the end."])
    founder_dna = manifest["founder_dna"]
    founder_description = "a 6% ATR floor, 1.4× volume multiplier, and RSI above 50"
    if "ema_slope_floor" in founder_dna:
        founder_description += (f", an EMA slope floor of {founder_dna['ema_slope_floor']:g}% per candle,"
                                f" and a {founder_dna['scan_sessions']}-candle scan")
    lines.extend([
        "", f"The founder genome uses {founder_description}. "
        "Terminal resident counts reflect the founders’ head start as well as survival and reproduction.",
        "", "## Price coverage", "",
        "| Year | Replay sessions | Stocks with any data | Stocks with every session |",
        "| --- | ---: | ---: | ---: |",
    ])
    for year, row in coverage["calendar_coverage"].items():
        lines.append(f"| {year} | {row['replay_sessions']} | {row['stocks_with_any_bars']:,} | {row['stocks_with_all_bars']:,} |")
    lines.extend([
        "", f"The source is a current-listings snapshot. Historical constituents and delisted securities can be absent. "
        f"The backfill flagged {coverage.get('price_basis_review', 0)} symbols with inconsistent price bases and "
        "left their earlier data out of the merged snapshot. The experiment measures survival and DNA, with no portfolio-return comparison.",
        "", "- [Run comparison](comparison.csv)", "- [Genome counts and terminal energy](genomes.csv)",
        "- [Lineage records](lineages.csv)", "- [Daily population](daily.csv)", "- [Replay settings](manifest.json)",
    ])
    temporary = output / "report.tmp"
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temporary.replace(output / "report.md")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, default=BACKFILL)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    settings, _ = load_mutation_settings(args.settings)
    frozen = output / "settings.json"
    with frozen.open("x", encoding="utf-8") as file:
        json.dump(settings, file, indent=2)
        file.write("\n")
    coverage = wait_for_history(args.history)
    print("Backfill complete. Starting the extended DSLX screen.", flush=True)
    subprocess.run([
        sys.executable, "-u", str(ROOT / "scripts/viral_swarm_genomes.py"),
        "--history", str(args.history), "--settings", str(frozen),
        "--output", str(output / "genome-features.csv"), "--workers", "8",
    ], check=True)
    subprocess.run([
        sys.executable, "-u", str(ROOT / "scripts/viral_swarm_evolution.py"),
        "--settings", str(frozen), "--output", str(output),
    ], check=True)
    write_report(output, coverage)
    print(f"Backtest complete: {output / 'report.md'}", flush=True)


if __name__ == "__main__":
    main()
