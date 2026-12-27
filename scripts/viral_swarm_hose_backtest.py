"""Replay the circular-hose swarm on the refreshed Nasdaq stock history."""

from __future__ import annotations

import argparse
from bisect import bisect_left
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd

from dslx_compression_backtest import SIGNAL_FIELDS, load_frame, load_json
from ETF_screener.kronos_candidates import TICKER_RE
from ETF_screener.swarm import HOSE_SETTINGS, SwarmRules
from kronos_reinvest_backtest import Rules, atomic_csv, atomic_json
from viral_swarm_backtest import FOUNDERS, SEEDS, replay, screen_ticker


ROOT = Path(__file__).resolve().parents[1]
EXPORTS = ROOT / "data/exports"
HISTORY = EXPORTS / "backtests/nasdaq-stock-history"
STUDY = EXPORTS / "backtests/optimization/compression-breakout-nasdaq-wide"
GENOME = STUDY / "strategies/baseline.dslx"
SETTINGS = HOSE_SETTINGS


def run_hose(days, closes, eligible, capacity, seed, rules, founders=FOUNDERS, *, founder_schedule=None):
    rng = np.random.default_rng(seed)
    size = closes.shape[1]
    hose = rng.permutation(size)
    position = np.argsort(hose)
    attached = {}
    last_close = {}
    supported = {}
    stats = []
    visited = set()
    started = False

    for day, quotes in zip(days, closes):
        matches = eligible.get(day, ())
        matches = {ticker for ticker in matches if np.isfinite(quotes[ticker])}
        if founder_schedule is None:
            spawn_founders = founders if not started and matches else 0
            started = started or bool(spawn_founders)
        else:
            spawn_founders = founder_schedule.get(day, 0)
        queue = [rules.initial_virus_energy] * spawn_founders
        births = deaths = stale_hosts = 0

        for ticker, residents in list(attached.items()):
            quote = quotes[ticker]
            if np.isfinite(quote):
                multiple = quote / last_close[ticker]
                last_close[ticker] = quote
            else:
                multiple = 1.0
                stale_hosts += 1
            keep = []
            for energy in residents:
                energy = energy * multiple - rules.attached_rent_per_session
                if energy <= 0:
                    deaths += 1
                    continue
                # A missing bar still incurs rent, but cannot create fresh offspring.
                if np.isfinite(quote):
                    for _ in range(rules.max_births_per_parent_per_session):
                        if energy < rules.reproduction_energy_threshold:
                            break
                        energy -= rules.child_energy
                        queue.append(rules.child_energy)
                        births += 1
                keep.append(energy)
            if keep:
                attached[ticker] = keep
            else:
                del attached[ticker]
                del last_close[ticker]

        # With one shared genome, each open matching position is exactly one
        # possible stop on the hose. Skip the runs of guaranteed mismatches.
        open_stops = sorted(position[ticker] for ticker in matches if len(attached.get(ticker, ())) < capacity)
        boarded = len(queue)
        admissions = founder_admissions = steps = 0
        for index, energy in enumerate(queue):
            if not open_stops:
                steps += size
                continue
            start = int(rng.integers(size))
            stop_index = bisect_left(open_stops, start) % len(open_stops)
            stop = open_stops[stop_index]
            ticker = hose[stop]
            steps += (int(stop) - start) % size + 1
            residents = attached.setdefault(ticker, [])
            residents.append(energy)
            last_close[ticker] = quotes[ticker]
            visited.add(ticker)
            admissions += 1
            founder_admissions += int(index < spawn_founders)
            if len(residents) == capacity:
                open_stops.pop(stop_index)

        resident_count = sum(map(len, attached.values()))
        busiest = sorted(map(len, attached.values()), reverse=True)[:5]
        supported[day] = {ticker: max(attached[ticker]) for ticker in matches if ticker in attached}
        stats.append({
            "date": day, "seed": seed, "capacity": capacity, "founders": spawn_founders,
            "boarded": boarded, "lap_steps": steps, "attachments": admissions,
            "founder_attachments": founder_admissions,
            "failed_laps": boarded - admissions, "births": births, "attached_deaths": deaths,
            "residents": resident_count, "active_hosts": len(attached), "distinct_hosts": len(visited),
            "stale_hosts": stale_hosts, "top_five_share": sum(busiest) / resident_count if resident_count else 0,
            "dslx_matches": len(matches), "supported_matches": len(supported[day]),
        })
    return supported, stats


def prioritize_signals(by_day, ticker_index, support):
    return {
        day: frame.assign(energy=frame.ticker.map(ticker_index).map(support[day]))
        .sort_values("energy", ascending=False, kind="stable")
        for day, frame in by_day.items() if day in support
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    output = args.output.resolve()
    prices = HISTORY / "prices"
    refresh = load_json(HISTORY / "summary.json")
    if refresh["traced_stocks"] != refresh["requested_stocks"] or refresh["retryable_errors"]:
        parser.error("The stock history refresh is incomplete.")
    if args.workers < 1:
        parser.error("Use at least one screening worker.")
    catalogue = load_json(EXPORTS / "nasdaq-stocks-only.json")
    requested = catalogue["tickers"]
    if len(requested) != refresh["requested_stocks"] or any(not TICKER_RE.fullmatch(t) for t in requested):
        parser.error("The refreshed stock catalogue has changed.")
    tickers = [ticker for ticker in requested if (prices / f"{ticker.lower()}_data.parquet").is_file()]
    absent = sorted(set(requested) - set(tickers))
    if len(absent) != refresh["stocks_without_any_bars"]:
        parser.error("Completed prices do not reconcile with the stock-history summary.")
    manifest = load_json(STUDY / "manifest.json")
    portfolio = Rules(**manifest["portfolio"])
    settings = load_json(SETTINGS)
    swarm_rules = SwarmRules(**settings)
    swarm_rules.validate()
    source = GENOME.read_text(encoding="utf-8")
    end = pd.Timestamp(refresh["as_of"])
    windows = {str(year): (pd.Timestamp(year=year, month=1, day=1),
                           min(pd.Timestamp(year=year, month=12, day=31), end))
               for year in range(2023, end.year + 1)}
    calendar = load_frame(prices / "nvda_data.parquet").Date
    prior = calendar[calendar < windows["2023"][0]].iloc[-1]
    days = pd.DatetimeIndex(calendar[calendar.between(prior, end)])

    output.mkdir(parents=True)
    (output / "baseline.dslx").write_text(source, encoding="utf-8")
    atomic_json(output / "manifest.json", {
        "prices": str(prices), "catalogue_timestamp": catalogue["file_creation_time"],
        "included_tickers": len(tickers), "missing_tickers": absent,
        "windows": {label: [start.date().isoformat(), end.date().isoformat()]
                    for label, (start, end) in windows.items()},
        "calendar_symbol": "NVDA", "portfolio": manifest["portfolio"], "swarm": settings,
        "dslx_warmup_sessions": manifest["min_prior_sessions"], "seeds": SEEDS, "founders": FOUNDERS,
        "startup": "Seed once per annual replay at the first observed DSLX match, including the prior close.",
        "host_ranking": "Highest resident energy among current DSLX matches, then median turnover.",
        "missing_close": "Carry last observed close and charge rent. Apply the full gap return on the next quote.",
    })

    evaluate = partial(screen_ticker, prices=prices, days=days, source=source,
                       warmup=manifest["min_prior_sessions"])
    columns, matches = [], []
    print(f"Screening {len(tickers):,} stocks over {len(days):,} closes", flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for index, (close, rows) in enumerate(pool.map(evaluate, tickers, chunksize=8), 1):
            columns.append(close)
            matches.extend(rows)
            if index % 200 == 0 or index == len(tickers):
                print(f"Screened {index:,}/{len(tickers):,}", flush=True)

    closes = np.column_stack(columns)
    signals = pd.DataFrame(matches, columns=SIGNAL_FIELDS).sort_values(
        ["signal_date", "median_turnover", "ticker"], ascending=[True, False, True],
    )
    atomic_csv(output / "daily-signals.csv", signals, index=False)
    by_day = {pd.Timestamp(day): group for day, group in signals.groupby("signal_date")}
    ticker_index = {ticker: i for i, ticker in enumerate(tickers)}
    eligible = {day: set(group.ticker.map(ticker_index)) for day, group in by_day.items()}

    combined, daily, coverage = [], [], []
    for period, (start, end) in windows.items():
        window_days = days[(days >= calendar[calendar < start].iloc[-1]) & (days <= end)]
        marks = closes[days.get_indexer(window_days)]
        present = np.isfinite(marks[window_days >= start])
        coverage.append({
            "period": period, "sessions": len(present), "tickers_with_any_bar": int(present.any(axis=0).sum()),
            "tickers_with_all_bars": int(present.all(axis=0).sum()),
            "median_daily_tickers": float(np.median(present.sum(axis=1))),
        })
        run = output / "runs" / period
        baseline = replay(start, end, prices, run / "plain", by_day, portfolio, calendar=calendar)
        combined.append({"period": period, "variant": "plain", **baseline})
        for capacity in swarm_rules.host_capacities_to_test:
            for seed in SEEDS:
                support, stats = run_hose(window_days, marks, eligible, capacity, seed, swarm_rules)
                daily.extend({"period": period, **row} for row in stats)
                prioritized = prioritize_signals(by_day, ticker_index, support)
                result = replay(start, end, prices, run / f"cap-{capacity}-{seed}", prioritized,
                                portfolio, calendar=calendar)
                combined.append({
                    "period": period, "variant": "prioritized", "capacity": capacity, "seed": seed,
                    **result, "births": sum(row["births"] for row in stats),
                    "failed_laps": sum(row["failed_laps"] for row in stats),
                    "distinct_hosts": stats[-1]["distinct_hosts"], "final_residents": stats[-1]["residents"],
                    "max_top_five_share": max(row["top_five_share"] for row in stats),
                })
            print(f"Completed {period} with capacity {capacity}", flush=True)
        atomic_csv(output / "comparison.csv", pd.DataFrame(combined), index=False, float_format="%.6f")
        atomic_csv(output / "swarm-daily.csv", pd.DataFrame(daily), index=False)
        atomic_csv(output / "coverage.csv", pd.DataFrame(coverage), index=False)
    print(f"Replay complete: {output / 'comparison.csv'}", flush=True)


if __name__ == "__main__":
    main()
