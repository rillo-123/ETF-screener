"""Replay parameterized compression-breakout entries on historical prices."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from dataclasses import asdict
from functools import partial
import json
import math
from pathlib import Path
import re
import shutil

import pandas as pd

from compare_kronos_reinvest_settings import signal_dates
from kronos_reinvest_backtest import ROOT, Rules, atomic_csv, atomic_json, load_frame, simulate
from ETF_screener.config_loader import get_paths, sqlite_price_database
from ETF_screener.dslx import CandleSeries, DSLXInterpreter, InsufficientHistory, _match_pattern
from ETF_screener.kronos_candidates import TICKER_RE, _eligible_catalogue_entry
from ETF_screener.swarm import render_strategies


DEFAULT_SETTINGS = ROOT / "config/backtests/dslx-compression-breakout.json"
WARMUP = 257
PRICE_FIELDS = ["Date", "Open", "High", "Low", "Close", "Volume"]
SIGNAL_FIELDS = ["variant", "signal_date", "ticker", "raw_score", "median_turnover"]
PORTFOLIO_DEFAULTS = {
    "capital": 100_000, "max_positions": 10, "min_position_size": 5_000,
    "position_size": 15_000, "fee_bps": 15, "stop_pct": 5, "trailing_drawdown_pct": 10,
    "profit_giveback_pct": None, "profit_trail_activation_pct": 2,
}


def load_json(path):
    with path.open(encoding="utf-8-sig") as file:
        return json.load(file)


def resolve_settings(settings):
    windows = {}
    previous_end = None
    for label, (start, end) in settings["windows"].items():
        start, end = pd.Timestamp(start), pd.Timestamp(end)
        if (not re.fullmatch(r"[a-z][a-z0-9_]*", label) or pd.isna(start) or pd.isna(end)
                or start.tz is not None or end.tz is not None or start >= end
                or start != start.normalize() or end != end.normalize()
                or (previous_end is not None and start <= previous_end)):
            raise ValueError(f"{label}: use chronological, non-overlapping date windows")
        windows[label] = (start, end)
        previous_end = end
    if next(iter(windows), None) != "tuning":
        raise ValueError("The first window must be named tuning")

    overrides = settings.get("portfolio", {})
    if overrides.keys() - PORTFOLIO_DEFAULTS.keys():
        raise ValueError("Unknown compression backtest portfolio setting")
    values = {**PORTFOLIO_DEFAULTS, **overrides}
    if any(type(n) not in (int, float) or not math.isfinite(n)
           for key, n in values.items() if key != "profit_giveback_pct" or n is not None):
        raise ValueError("Portfolio settings must be finite numbers")
    if (type(values["max_positions"]) is not int or values["max_positions"] < 1
            or not 0 < values["min_position_size"] <= values["position_size"] <= values["capital"]
            or not 0 <= values["fee_bps"] < 10_000 or not 0 < values["stop_pct"] < 100
            or not 0 <= values["trailing_drawdown_pct"] < 100):
        raise ValueError("Check portfolio sizing, fees, and stop limits")
    giveback = values["profit_giveback_pct"]
    if giveback is not None and (
        not 0 < giveback < 100
        or values["profit_trail_activation_pct"] <= 0
        or values["trailing_drawdown_pct"] != 0
    ):
        raise ValueError("Use a profit giveback between 0 and 100, a positive activation threshold, "
                         "and set trailing_drawdown_pct to 0")
    rules = Rules(**values, trade_schedule="monday", take_profit=False, holding_days=0)
    return windows, rules


def evaluate_ticker(ticker, prices, signal_days, strategies, warmup=WARMUP):
    frame = load_frame(prices / f"{ticker.lower()}_data.parquet")
    endpoints = frame.Date.searchsorted(signal_days)
    turnover = (frame.Close * frame.Volume).rolling(20).median()
    baseline = DSLXInterpreter.from_program(strategies["baseline"][1])
    series = CandleSeries(frame, style=baseline.strategy.candle_style)
    eligible = baseline._historical_universe_mask(frame).to_numpy()
    rows = []
    for label, (parameters, source) in strategies.items():
        evaluator = baseline if label == "baseline" else DSLXInterpreter.from_program(source)
        strategy = evaluator.strategy
        for day, endpoint in zip(signal_days, endpoints):
            if (endpoint < warmup or endpoint >= len(frame) or frame.Date.iat[endpoint] != day
                    or not eligible[endpoint]):
                continue
            oldest = max(0, endpoint - parameters["scan_sessions"] + 1)
            for index in range(endpoint, oldest - 1, -1):
                try:
                    match, _, _ = _match_pattern(strategy, strategy.entry_struct, series, index)
                except InsufficientHistory:
                    continue
                if match:
                    rows.append((label, day.date().isoformat(), ticker, 1.0, turnover.iat[endpoint]))
                    break
    return rows


def replay(windows, strategies, signals, prices, rules, output):
    rankings = dict(tuple(signals.groupby(["variant", "signal_date"], sort=False)))
    empty = signals.iloc[:0]
    comparison = []
    for period, (start, end) in windows.items():
        for label, (parameters, _) in strategies.items():
            run = output / "runs" / period / label
            run.mkdir(parents=True)

            def rank(day):
                return rankings.get((label, day.date().isoformat()), empty)

            with (run / "run.log").open("w", encoding="utf-8") as log, redirect_stdout(log):
                summary = simulate(start, end, prices, run, rank, rules)
            summary["caveats"] = [
                caveat for caveat in summary["caveats"]
                if caveat != "Kronos raw scores are model path fractions."
            ]
            summary["caveats"].append("DSLX supplies entries; portfolio rules supply exits.")
            atomic_json(run / "summary.json", summary)
            trades = pd.read_csv(run / "trades.csv").drop(columns="entry_raw_score", errors="ignore")
            atomic_csv(run / "trades.csv", trades, index=False)
            equity = pd.read_csv(run / "equity.csv")
            active = equity.loc[equity.phase.eq("close") & equity.date.lt(summary["liquidation_date"])]
            comparison.append({
                "period": period, "variant": label, **parameters,
                "return_pct": summary["total_return_pct"], "max_drawdown_pct": summary["max_drawdown_pct"],
                "completed_sales": summary["completed_sales"], "liquidation_date": summary["liquidation_date"],
                "mean_cash_pct": float((100 * active.cash / active.closing_value).mean()),
            })
        if period == "tuning":
            chosen = min(comparison, key=lambda row: (
                -row["return_pct"], row["max_drawdown_pct"], row["variant"] != "baseline", row["variant"],
            ))
            label = chosen["variant"]
            shutil.copyfile(output / "strategies" / f"{label}.dslx", output / "selected.dslx")
            atomic_json(output / "selection.json", chosen)
        atomic_csv(output / "comparison.csv", pd.DataFrame(comparison), index=False, float_format="%.4f")
        print(f"Completed {period}", flush=True)


def replay_frozen_study(study, settings, windows, rules, output):
    manifest = load_json(study / "manifest.json")
    # Portfolio changes are independent of DSLX signals, so replay the frozen
    # inputs and original rules only when all signal settings still agree.
    signal_settings = {key: value for key, value in settings.items() if key != "portfolio"}
    original_settings = {key: value for key, value in manifest["settings"].items() if key != "portfolio"}
    if signal_settings != original_settings:
        raise ValueError("Reusing signals requires the original universe, windows, and entry variants")
    strategies = {
        label: (parameters, (study / "strategies" / f"{label}.dslx").read_text(encoding="utf-8"))
        for label, parameters in manifest["variant_parameters"].items()
    }
    signals = pd.read_csv(study / "signals.csv", keep_default_na=False).assign(raw_score=1.0)
    original_study = Path(manifest.get("signal_study", study))
    prices = original_study / "prices"
    if not (prices / "aapl_data.parquet").is_file():
        raise ValueError("The study's frozen price directory is unavailable")
    output.mkdir(parents=True)
    shutil.copytree(study / "strategies", output / "strategies")
    shutil.copyfile(study / "signals.csv", output / "signals.csv")
    atomic_json(output / "manifest.json", {
        **manifest, "settings": settings, "portfolio": asdict(rules), "signal_study": str(original_study),
    })
    replay(windows, strategies, signals, prices, rules, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--prices", type=Path, help="Override the local Parquet directory")
    inputs.add_argument("--signal-study", type=Path, help="Reuse a prior study's frozen entry signals and prices")
    parser.add_argument("--output", type=Path, required=True, help="New directory for the study")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    settings = load_json(args.settings)
    windows, rules = resolve_settings(settings)
    warmup = settings.get("warmup_sessions", WARMUP)
    if type(warmup) is not int or warmup < 0:
        parser.error("warmup_sessions must be a nonnegative integer")
    if args.workers < 1 or args.output.exists():
        parser.error("Use at least one worker and a new output directory")
    output = args.output.resolve()
    if args.signal_study is not None:
        replay_frozen_study(args.signal_study.resolve(), settings, windows, rules, output)
        print(f"Results: {output / 'comparison.csv'}", flush=True)
        return
    strategies = {label: (parameters, source) for label, parameters, source
                  in render_strategies(settings.get("variants", {}))}
    source = args.prices or ROOT / get_paths()["data"]["parquet"]
    database = sqlite_price_database(source)
    universe = load_json(ROOT / settings["universe"])
    if "tickers" in universe:
        tickers = list(dict.fromkeys(ticker.upper() for ticker in universe["tickers"]))
    else:
        blacklist = load_json(ROOT / settings["blacklist"]) if "blacklist" in settings else {}
        tickers = [
            ticker for ticker, item in universe.items()
            if TICKER_RE.fullmatch(ticker) and ticker not in blacklist
            and _eligible_catalogue_entry("nasdaq", item)
        ]
    if not tickers or any(not TICKER_RE.fullmatch(ticker) for ticker in tickers):
        parser.error("Use a nonempty universe with valid ticker symbols")

    calendar = (
        load_frame(source / "aapl_data.parquet").Date.dt.tz_localize(None)
        .dt.normalize().drop_duplicates().tolist()
    )
    last_date = max(end for _, end in windows.values())
    if not calendar or next(iter(windows.values()))[0] <= calendar[0] or last_date > calendar[-1]:
        parser.error("The calendar must cover every window and include a prior session")
    signal_days = sorted({day for window in windows.values() for day in signal_dates(calendar, *window)})
    prices = output / "prices"
    prices.mkdir(parents=True)
    (output / "strategies").mkdir()
    for label, (_, text) in strategies.items():
        (output / "strategies" / f"{label}.dslx").write_text(text, encoding="utf-8")
    missing = []
    insufficient_history = []
    for ticker in dict.fromkeys([*tickers, "AAPL"]):
        filename = f"{ticker.lower()}_data.parquet"
        if database is None and not (source / filename).is_file():
            missing.append(ticker)
            continue
        frame = load_frame(source / filename)
        if frame.empty:
            missing.append(ticker)
            continue
        frame["Date"] = frame.Date.dt.tz_localize(None).dt.normalize()
        frame = frame.drop_duplicates("Date", keep="last")
        if ticker != "AAPL" and (
            frame.Date.lt(signal_days[-1]).sum() < warmup
            or frame.Date.ge(signal_days[0]).sum() == 0
        ):
            insufficient_history.append(ticker)
            continue
        frame.loc[frame.Date.le(last_date), PRICE_FIELDS].to_parquet(
            prices / filename, index=False,
        )
    excluded = set(missing) | set(insufficient_history)
    included = [ticker for ticker in tickers if ticker not in excluded]
    if not included:
        raise ValueError("The selected universe has no local price histories")
    atomic_json(output / "manifest.json", {
        "settings": settings, "portfolio": asdict(rules), "universe": universe,
        "price_source": str(source.resolve()), "included_tickers": included, "missing_tickers": missing,
        "insufficient_history_tickers": insufficient_history,
        "min_prior_sessions": warmup, "variant_parameters": {k: v[0] for k, v in strategies.items()},
        "entry_priority": "descending 20-session median dollar turnover, then symbol",
        "selection_metric": "highest tuning return, then lowest drawdown, then baseline",
    })
    print(f"Frozen {len(included)} ticker histories for {len(strategies)} variants", flush=True)
    evaluate = partial(evaluate_ticker, prices=prices, signal_days=signal_days, strategies=strategies, warmup=warmup)
    rows = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for count, matches in enumerate(pool.map(evaluate, included, chunksize=4), 1):
            rows.extend(matches)
            if count % 50 == 0 or count == len(included):
                print(f"Screened {count}/{len(included)} tickers", flush=True)
    signals = pd.DataFrame(rows, columns=SIGNAL_FIELDS).sort_values(
        ["variant", "signal_date", "median_turnover", "ticker"],
        ascending=[True, True, False, True],
    )
    atomic_csv(output / "signals.csv", signals.drop(columns="raw_score"), index=False)
    replay(windows, strategies, signals, prices, rules, output)
    print(f"Results: {output / 'comparison.csv'}", flush=True)


if __name__ == "__main__":
    main()
