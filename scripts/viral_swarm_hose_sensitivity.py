"""Compare staggered founder arrivals and daily rent using a completed hose replay."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd

from dslx_compression_backtest import load_frame, load_json
from kronos_reinvest_backtest import Rules, atomic_csv, atomic_json
from viral_swarm_backtest import replay
from viral_swarm_hose_backtest import EXPORTS, SwarmRules, prioritize_signals, run_hose


DEFAULT_CONTROL = EXPORTS / "backtests/viral-swarm-hose-replay"
LOW_RENT = 0.05


def portfolio_replay(job, prices, portfolio, calendar):
    start, end, folder, rankings, row = job
    result = replay(start, end, prices, folder, rankings, portfolio, calendar=calendar)
    return {**row, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, default=DEFAULT_CONTROL)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    control = args.control.resolve()
    output = args.output.resolve()
    manifest = load_json(control / "manifest.json")
    reference = pd.read_csv(control / "comparison.csv", dtype={"period": str})
    reference_daily = pd.read_csv(control / "swarm-daily.csv", dtype={"period": str})
    signals = pd.read_csv(control / "daily-signals.csv", keep_default_na=False)
    if args.workers < 1:
        parser.error("Use at least one portfolio replay worker.")
    catalogue = load_json(EXPORTS / "nasdaq-stocks-only.json")
    if manifest["catalogue_timestamp"] != catalogue["file_creation_time"]:
        parser.error("The original ticker catalogue is required to reproduce the hose order.")
    missing = set(manifest["missing_tickers"])
    tickers = [ticker for ticker in catalogue["tickers"] if ticker not in missing]
    if len(tickers) != manifest["included_tickers"]:
        parser.error("The ticker catalogue does not match the control.")
    ticker_index = {ticker: i for i, ticker in enumerate(tickers)}

    prices = Path(manifest["prices"])
    portfolio = Rules(**manifest["portfolio"])
    rules = SwarmRules(**manifest["swarm"])
    rules.validate()
    treatments = {
        "staggered_base_rent": rules,
        "staggered_low_rent": replace(rules, attached_rent_per_session=LOW_RENT),
    }
    windows = {label: tuple(map(pd.Timestamp, dates)) for label, dates in manifest["windows"].items()}
    founders = manifest["founders"]
    seeds = manifest["seeds"]
    capacities = rules.host_capacities_to_test
    expected = len(windows) * (1 + len(capacities) * len(seeds))
    if len(reference) != expected or set(reference.period) != set(windows):
        parser.error("The original control replay must be complete.")

    calendar = load_frame(prices / f"{manifest['calendar_symbol'].lower()}_data.parquet").Date
    prior = calendar[calendar < min(start for start, _ in windows.values())].iloc[-1]
    days = pd.DatetimeIndex(calendar[calendar.between(prior, max(end for _, end in windows.values()))])
    closes = np.full((len(days), len(tickers)), np.nan)
    for ticker in sorted(set(signals.ticker)):
        frame = load_frame(prices / f"{ticker.lower()}_data.parquet")
        aligned = frame.set_index("Date").Close.reindex(days).to_numpy(dtype=float)
        closes[:, ticker_index[ticker]] = np.where(np.isfinite(aligned) & (aligned > 0), aligned, np.nan)

    by_day = {pd.Timestamp(day): group for day, group in signals.groupby("signal_date")}
    eligible = {day: set(group.ticker.map(ticker_index)) for day, group in by_day.items()}
    for index, day in enumerate(days):
        if any(not np.isfinite(closes[index, ticker]) for ticker in eligible.get(day, ())):
            parser.error(f"An original signal has no valid close in the current snapshot on {day.date()}.")

    output.mkdir(parents=True)
    atomic_json(output / "manifest.json", {
        **manifest,
        "control_replay": str(control),
        "staggered_startup": f"One founder per session on the first {founders} sessions of each replay year.",
        "treatments": {name: rules.attached_rent_per_session for name, rules in treatments.items()},
    })
    comparison, diagnostics = [], []
    run_portfolio = partial(portfolio_replay, prices=prices, portfolio=portfolio, calendar=calendar)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for period, (start, end) in windows.items():
            prior = calendar[calendar < start].iloc[-1]
            window_days = days[(days >= prior) & (days <= end)]
            window_closes = closes[days.get_indexer(window_days)]
            founder_days = window_days[window_days >= start][:founders]
            if len(founder_days) != founders:
                raise ValueError(f"{period} has too few sessions to preserve the founder budget.")
            founder_schedule = dict.fromkeys(founder_days, 1)
            for row in reference.loc[reference.period.eq(period)].to_dict("records"):
                if row["variant"] == "plain":
                    comparison.append({**row, "treatment": "plain"})
                    continue
                batch = reference_daily.loc[
                    reference_daily.period.eq(period) & reference_daily.capacity.eq(row["capacity"])
                    & reference_daily.seed.eq(row["seed"])
                ]
                founder_attached = int(batch.loc[batch.founders.gt(0), "attachments"].sum())
                comparison.append({
                    **row, "treatment": "batch_base_rent", "rent": rules.attached_rent_per_session,
                    "founder_attachments": founder_attached,
                    "child_attachments": int(batch.attachments.sum()) - founder_attached,
                    "peak_residents": int(batch.residents.max()),
                })

            jobs = []
            for treatment, settings in treatments.items():
                for capacity in capacities:
                    for seed in seeds:
                        support, stats = run_hose(
                            window_days, window_closes, eligible, capacity, seed, settings,
                            founders=founders, founder_schedule=founder_schedule,
                        )
                        diagnostics.extend({"period": period, "treatment": treatment, **row} for row in stats)
                        founder_attachments = sum(row["founder_attachments"] for row in stats)
                        row = {
                            "period": period, "variant": "prioritized", "treatment": treatment,
                            "capacity": capacity, "seed": seed, "rent": settings.attached_rent_per_session,
                            "founder_attachments": founder_attachments,
                            "child_attachments": sum(row["attachments"] for row in stats) - founder_attachments,
                            "births": sum(row["births"] for row in stats),
                            "failed_laps": sum(row["failed_laps"] for row in stats),
                            "distinct_hosts": stats[-1]["distinct_hosts"],
                            "final_residents": stats[-1]["residents"],
                            "peak_residents": max(row["residents"] for row in stats),
                        }
                        folder = output / "runs" / period / f"{treatment}-{capacity}-{seed}"
                        jobs.append((start, end, folder, prioritize_signals(by_day, ticker_index, support), row))
            comparison.extend(pool.map(run_portfolio, jobs))
            atomic_csv(output / "comparison.csv", pd.DataFrame(comparison), index=False, float_format="%.6f")
            atomic_csv(output / "swarm-daily.csv", pd.DataFrame(diagnostics), index=False)
            print(f"Completed {period} for both rents and both capacities across {len(seeds)} seeds.", flush=True)


if __name__ == "__main__":
    main()
