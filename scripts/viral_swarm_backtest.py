"""Replay random-jump DSLX viruses and compare their entries with plain DSLX."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from functools import lru_cache, partial
from pathlib import Path

import numpy as np
import pandas as pd

from compare_kronos_reinvest_settings import signal_dates
from dslx_compression_backtest import SIGNAL_FIELDS, load_frame, load_json
from ETF_screener.dslx import CandleSeries, DSLXInterpreter, InsufficientHistory, _match_pattern
from ETF_screener.swarm import FOUNDERS
from kronos_reinvest_backtest import Rules, atomic_csv, atomic_json, simulate


ENERGY = 10.0
SOUP_DECAY = 0.25
RENT = 0.5
ATTEMPTS = (1, 5, 20)
SEEDS = (11, 23, 47)
SCAN_SESSIONS = 3


def screen_ticker(ticker, prices, days, source, warmup):
    frame = load_frame(prices / f"{ticker.lower()}_data.parquet")
    endpoints = pd.DatetimeIndex(frame.Date).get_indexer(days)
    close = frame.Close.to_numpy(dtype=float)
    observed = endpoints >= 0
    aligned = np.full(len(days), np.nan)
    aligned[observed] = close[endpoints[observed]]
    aligned[~np.isfinite(aligned) | (aligned <= 0)] = np.nan

    interpreter = DSLXInterpreter.from_program(source)
    strategy = interpreter.strategy
    series = CandleSeries(frame, style=strategy.candle_style)
    eligible = interpreter._historical_universe_mask(frame).to_numpy()
    turnover = (frame.Close * frame.Volume).rolling(20).median().to_numpy()

    @lru_cache(maxsize=SCAN_SESSIONS)
    def matches(index):
        try:
            return _match_pattern(strategy, strategy.entry_struct, series, index)[0]
        except InsufficientHistory:
            return False

    signals = []
    for day, endpoint in zip(days, endpoints):
        if endpoint < warmup or not eligible[endpoint]:
            continue
        oldest = max(0, endpoint - SCAN_SESSIONS + 1)
        if any(matches(index) for index in range(endpoint, oldest - 1, -1)):
            signals.append(("baseline", day.date().isoformat(), ticker, 1.0, turnover[endpoint]))
    return aligned, signals


def swarm(days, closes, eligible, draws, seed):
    rng = np.random.default_rng(seed)
    soup = np.full(FOUNDERS, ENERGY)
    attached = {}
    supported = {}
    stats = []
    for index, day in enumerate(days):
        previous = closes[index - 1] if index else None
        current = closes[index]
        dead_attached = births = 0
        for ticker, energy in list(attached.items()):
            if previous is not None and np.isfinite(previous[ticker]) and np.isfinite(current[ticker]):
                change = 100 * (current[ticker] / previous[ticker] - 1)
                energy += change - (RENT if change < 0 else 0)
                if energy <= 0:
                    del attached[ticker]
                    dead_attached += 1
                    continue
                if change > 0 and energy >= 2 * ENERGY:
                    energy -= ENERGY
                    births += 1
                attached[ticker] = energy

        soup -= SOUP_DECAY
        dead_free = int((soup <= 0).sum())
        soup = soup[soup > 0]
        available = np.flatnonzero(np.isfinite(current))
        matches = eligible.get(day, set())
        attempts = 0
        success = np.zeros(len(soup), dtype=bool)
        if len(available) and len(soup):
            samples = rng.choice(available, size=(len(soup), draws), replace=True)
            for agent, candidates in enumerate(samples):
                for ticker in candidates:
                    attempts += 1
                    if ticker in matches and ticker not in attached:
                        attached[ticker] = soup[agent]
                        success[agent] = True
                        break
        soup = np.concatenate((soup[~success], np.full(births, ENERGY)))
        supported[day] = {ticker: attached[ticker] for ticker in matches if ticker in attached}
        stats.append({
            "date": day, "seed": seed, "draws_per_session": draws, "attempts": attempts,
            "attachments": int(success.sum()), "births": births, "dead_free": dead_free,
            "dead_attached": dead_attached, "free": len(soup), "attached": len(attached),
            "dslx_matches": len(matches), "supported_matches": len(supported[day]),
        })
    return supported, stats


def replay(start, end, prices, run, rankings, rules, *, calendar=None):
    run.mkdir(parents=True, exist_ok=True)
    empty = pd.DataFrame(columns=SIGNAL_FIELDS)
    with (run / "run.log").open("w", encoding="utf-8") as log, redirect_stdout(log):
        result = simulate(start, end, prices, run, lambda day: rankings.get(day, empty), rules, calendar=calendar)
    result["caveats"] = [
        caveat for caveat in result["caveats"] if "Kronos raw scores" not in caveat
    ]
    atomic_json(run / "summary.json", result)
    equity = pd.read_csv(run / "equity.csv")
    active = equity.loc[equity.phase.eq("close") & equity.date.lt(result["liquidation_date"])]
    return {
        "return_pct": result["total_return_pct"],
        "max_drawdown_pct": result["max_drawdown_pct"],
        "completed_sales": result["completed_sales"],
        "mean_cash_pct": float((100 * active.cash / active.closing_value).mean()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    study = args.study.resolve()
    output = args.output.resolve()
    output.mkdir(parents=True)
    manifest = load_json(study / "manifest.json")
    prices = study / "prices"
    source = (study / "strategies" / "baseline.dslx").read_text(encoding="utf-8")
    tickers = manifest["included_tickers"]
    windows = {label: tuple(map(pd.Timestamp, dates))
               for label, dates in manifest["settings"]["windows"].items()}
    rules = Rules(**manifest["portfolio"])
    calendar = load_frame(prices / "aapl_data.parquet").Date
    start, end = next(iter(windows.values()))[0], max(end for _, end in windows.values())
    first_signal = calendar[calendar < start].iloc[-1]
    days = pd.DatetimeIndex(calendar[calendar.between(first_signal, end)])
    atomic_json(output / "manifest.json", {
        "source_study": str(study), "windows": manifest["settings"]["windows"],
        "portfolio": manifest["portfolio"], "universe_tickers": len(tickers),
        "genome": "baseline.dslx", "founders": FOUNDERS, "founder_and_child_energy": ENERGY,
        "daily_soup_decay": SOUP_DECAY, "falling_session_rent": RENT,
        "draws_per_free_virus_per_session": ATTEMPTS, "seeds": SEEDS,
        "birth_threshold": 2 * ENERGY, "birth_cost": ENERGY, "max_births_per_parent_per_session": 1,
        "sampling": "Uniform over symbols with a positive close that session; with replacement.",
        "host_energy": "Daily close return in percentage points; no update without consecutive valid closes.",
        "lifecycle": "Each window starts independently at its prior close. Newborns first jump next session.",
        "occupancy": "One virus per ticker. No spontaneous detachments or founder replenishment.",
    })
    (output / "baseline.dslx").write_text(source, encoding="utf-8")
    evaluate = partial(screen_ticker, prices=prices, days=days, source=source,
                       warmup=manifest["min_prior_sessions"])
    columns, matches = [], []
    print(f"Screening {len(tickers)} tickers over {len(days)} sessions", flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for i, (close, rows) in enumerate(pool.map(evaluate, tickers, chunksize=8), 1):
            columns.append(close)
            matches.extend(rows)
            if i % 200 == 0 or i == len(tickers):
                print(f"Screened {i}/{len(tickers)}", flush=True)
    closes = np.column_stack(columns)
    signals = pd.DataFrame(matches, columns=SIGNAL_FIELDS).sort_values(
        ["signal_date", "median_turnover", "ticker"], ascending=[True, False, True],
    )
    atomic_csv(output / "daily-signals.csv", signals, index=False)
    by_day = {pd.Timestamp(day): group for day, group in signals.groupby("signal_date")}
    recorded = pd.read_csv(study / "signals.csv", keep_default_na=False)
    weekly_days = {d for window in windows.values() for d in signal_dates(calendar.tolist(), *window)}
    daily_weekly = {(day, ticker) for _, day, ticker, _, _ in matches if pd.Timestamp(day) in weekly_days}
    original_weekly = set(zip(recorded.signal_date, recorded.ticker))
    if daily_weekly != original_weekly:
        raise ValueError(f"Daily screen disagrees with frozen weekly screen on "
                         f"{len(daily_weekly ^ original_weekly)} ticker-days")
    print(f"Verified {len(original_weekly)} frozen weekly signals", flush=True)
    index_by_ticker = {ticker: i for i, ticker in enumerate(tickers)}
    eligible = {day: set(group.ticker.map(index_by_ticker)) for day, group in by_day.items()}
    comparisons, diagnostics = [], []
    for period, (start, end) in windows.items():
        window_days = days[(days >= calendar[calendar < start].iloc[-1]) & (days <= end)]
        window_closes = closes[days.get_indexer(window_days)]
        trades = signal_dates(calendar.tolist(), start, end)
        run = output / "runs" / period
        baseline = replay(start, end, prices, run / "plain", by_day, rules)
        comparisons.append({"period": period, "variant": "plain", **baseline})
        for draws in ATTEMPTS:
            for seed in SEEDS:
                support, stats = swarm(window_days, window_closes, eligible, draws, seed)
                diagnostics.extend({"period": period, **row} for row in stats)
                filtered, prioritized = {}, {}
                for day in trades:
                    if day not in by_day:
                        continue
                    frame = by_day[day]
                    energy = frame.ticker.map(index_by_ticker).map(support[day])
                    ranked = frame.assign(energy=energy).sort_values("energy", ascending=False, kind="stable")
                    filtered[day] = ranked[ranked.energy.notna()]
                    prioritized[day] = ranked
                for variant, rankings in (("prioritized", prioritized), ("swarm_only", filtered)):
                    result = replay(start, end, prices, run / f"{variant}-{draws}-{seed}", rankings, rules)
                    comparisons.append({
                        "period": period, "variant": variant, "draws_per_session": draws, "seed": seed,
                        **result, "supported_trade_signals": sum(map(len, filtered.values())),
                    })
            print(f"Completed {period} at {draws} draws/session across {len(SEEDS)} seeds", flush=True)
            atomic_csv(output / "comparison.csv", pd.DataFrame(comparisons), index=False, float_format="%.4f")
            atomic_csv(output / "swarm-daily.csv", pd.DataFrame(diagnostics), index=False)


if __name__ == "__main__":
    main()
