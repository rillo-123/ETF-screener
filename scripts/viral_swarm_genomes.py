"""Screen the causal compression-breakout pattern across bounded DSLX genomes."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

import pandas as pd

from dslx_compression_backtest import load_frame, load_json
from ETF_screener.swarm import (
    FEATURES, FOUNDER, MUTATION_SETTINGS, TRAIT_NAMES, feature_rows as screen_features,
    load_mutation_settings, matching_rows, parameters, render_strategies,
)
from kronos_reinvest_backtest import atomic_csv, atomic_json
from viral_swarm_hose_sensitivity import DEFAULT_CONTROL


DEFAULT_SETTINGS = MUTATION_SETTINGS
def feature_rows(ticker, prices, days, source, warmup, minima, scan):
    frame = load_frame(prices / f"{ticker.lower()}_data.parquet")
    return screen_features(ticker, frame, days, source, warmup, minima, scan)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, default=DEFAULT_CONTROL)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    parser.add_argument("--history", type=Path, help="Use a completed extended stock snapshot.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    control = args.control.resolve()
    manifest = load_json(control / "manifest.json")
    _, traits = load_mutation_settings(args.settings)
    prices = Path(manifest["prices"])
    calendar_symbol = manifest["calendar_symbol"]
    start = min(pd.Timestamp(dates[0]) for dates in manifest["windows"].values())
    end = max(pd.Timestamp(dates[1]) for dates in manifest["windows"].values())
    catalogue = load_json(control.parent.parent / "nasdaq-stocks-only.json")
    if catalogue["file_creation_time"] != manifest["catalogue_timestamp"]:
        parser.error("Use the original stock catalogue for the control replay.")
    if args.history:
        history = args.history.resolve()
        coverage = load_json(history / "summary.json")
        if (coverage["requested_stocks"] != len(catalogue["tickers"])
                or coverage["traced_stocks"] != coverage["requested_stocks"] or coverage["retryable_errors"]
                or coverage["catalogue_timestamp"] != catalogue["file_creation_time"]):
            parser.error("The extended price snapshot must be complete for the original catalogue.")
        prices = history / "prices"
        calendar_symbol = coverage["calendar_symbol"]
        start = pd.Timestamp(year=coverage["target_first_year"], month=1, day=1)
        end = pd.Timestamp(coverage["as_of"])
    calendar = load_frame(prices / f"{calendar_symbol.lower()}_data.parquet").Date
    prior = calendar[calendar < start].iloc[-1]
    days = pd.DatetimeIndex(calendar[calendar.between(prior, end)])
    tickers = [ticker for ticker in catalogue["tickers"] if (prices / f"{ticker.lower()}_data.parquet").is_file()]
    expected_count = (coverage["requested_stocks"] - coverage["stocks_without_any_bars"]
                      if args.history else manifest["included_tickers"])
    if len(tickers) != expected_count:
        parser.error("Price files disagree with the snapshot's coverage report.")
    minima = parameters((0,) * len(TRAIT_NAMES), traits)
    scan = max(traits["scan_sessions"])
    loose = dict((label, source) for label, _, source in render_strategies(
        {"loose": {**minima, "scan_sessions": scan}}
    ))
    if loose["baseline"] != (control / "baseline.dslx").read_text(encoding="utf-8"):
        parser.error("The founder DSLX must match the screened control.")
    evaluate = partial(feature_rows, prices=prices, days=days, source=loose["loose"],
                       warmup=manifest["dslx_warmup_sessions"], minima=minima, scan=scan)
    rows = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for index, result in enumerate(pool.map(evaluate, tickers, chunksize=8), 1):
            rows.extend(result)
            if index % 400 == 0 or index == len(tickers):
                print(f"Screened {index:,}/{len(tickers):,} stocks", flush=True)
    features = pd.DataFrame(rows, columns=FEATURES).sort_values(["signal_date", "ticker"])
    founder = matching_rows(features, FOUNDER, traits)
    if not args.history:
        expected = pd.read_csv(control / "daily-signals.csv", keep_default_na=False)
        expected_keys = set(zip(expected.signal_date, expected.ticker))
        difference = expected_keys ^ set(zip(founder.signal_date, founder.ticker))
        if difference:
            raise ValueError(f"Founder genome differs from the original screen on {len(difference)} ticker-days.")
        print(f"Verified the founder's {len(expected):,} matches against the control.", flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_csv(args.output, features, index=False)
    atomic_json(args.output.with_suffix(".json"), {
        "control": str(control), "prices": str(prices), "tickers": tickers,
        "calendar_symbol": calendar_symbol, "from": start.date().isoformat(), "through": end.date().isoformat(),
        "traits": traits, "extended_history": bool(args.history),
    })
    print(f"Cached {len(features):,} candidate rows.", flush=True)


if __name__ == "__main__":
    main()
