"""Trade four Kronos-ranked positions, recording dated scores and portfolio equity."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import torch
import pandas as pd

from ETF_screener.config_loader import get_paths, sqlite_price_database
from ETF_screener.kronos_candidates import CATALOGUES, TICKER_RE, _eligible_catalogue_entry, candidate_metrics
from ETF_screener.kronos_forecast_cache import ForecastCache
from ETF_screener.kronos_outcomes import FRICTION, target_price
from kronos_target_research import (
    forecast_environment, forecast_key, forecast_paths, input_candles,
    load_frame, load_predictor,
)
from ETF_screener.kronos_outcomes import score_path_summaries

ROOT = Path(__file__).resolve().parents[1]


class RankingService:
    def __init__(self, config: dict, prices: Path, output: Path, device: str,
                 *, catalogue_path: Path | None = None):
        self.config = config
        self.prices = prices
        self.output = output
        self.device = "cuda:0" if device == "auto" and torch.cuda.is_available() else ("cpu" if device == "auto" else device)
        catalogue_path = catalogue_path or ROOT / "config" / CATALOGUES[config["universe"]]
        self.catalogue = json.loads(catalogue_path.read_text(encoding="utf-8"))
        self.predictor = None
        self.environment = forecast_environment(self.device)
        self.cache = ForecastCache(output / "forecasts.sqlite3")
        (output / "rankings").mkdir(parents=True, exist_ok=True)

    def rank(self, date: pd.Timestamp) -> pd.DataFrame:
        saved = self.output / "rankings" / f"{date.date()}.csv"
        if saved.exists():
            return pd.read_csv(saved)
        c = self.config
        eligible = []
        for ticker, item in self.catalogue.items():
            symbol = str(ticker).upper()
            if not TICKER_RE.fullmatch(symbol) or not _eligible_catalogue_entry(c["universe"], item):
                continue
            path = self.prices / f"{symbol.lower()}_data.parquet"
            if not path.is_file() and sqlite_price_database(self.prices) is None:
                continue
            try:
                frame = load_frame(path)
                frame = frame.loc[frame.Date <= date]
                max_age = 0 if c.get("exact_signal_date") else 4
                if frame.empty or (date - frame.Date.iloc[-1]).days > max_age:
                    continue
                metrics, _ = candidate_metrics(
                    frame, lookback=c["lookback"], min_turnover=c["min_turnover"],
                    min_price=c["min_price"], max_price=c.get("max_price"),
                    min_volume_ratio=c["min_volume_ratio"], max_drawdown_pct=c["max_drawdown_pct"],
                    min_20d_return_pct=c["min_20d_return_pct"], max_20d_return_pct=c.get("max_20d_return_pct"),
                    min_range_pct=c["min_range_pct"], recent_gain_days=c.get("recent_gain_days"),
                    min_recent_gain_pct=c.get("min_recent_gain_pct"),
                )
                if metrics is not None:
                    eligible.append((symbol, frame, metrics))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        eligible.sort(key=lambda row: (-row[2]["volume_ratio"], -row[2]["median_turnover"], row[0]))
        chosen = eligible[:c["max_stocks"]]
        print(f"{date.date()}: scoring {len(chosen)} of {len(eligible)} eligible tickers", flush=True)
        if not chosen:
            if c.get("allow_empty_ranking"):
                return pd.DataFrame(columns=["ticker", "signal_date", "raw_score"])
            raise ValueError(f"No eligible {c['universe']} tickers on {date.date()}")
        rows = []
        for number, (ticker, frame, metrics) in enumerate(chosen, 1):
            candles = input_candles(frame, c["lookback"])
            x_dates = frame.Date.tail(len(candles)).reset_index(drop=True)
            future = pd.Series(pd.bdate_range(date + pd.Timedelta(days=1), periods=c["days"]))
            identity = f"{c['seed']}:{ticker}:{x_dates.iloc[-1]}"
            seed = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], "little")
            key = forecast_key(self.environment, candles, x_dates, future, c["days"], c["paths"], seed)
            prices = self.cache.get(key, c["paths"])
            if prices is None:
                if self.predictor is None:
                    self.predictor = load_predictor(self.device)
                prices = forecast_paths(self.predictor, candles, x_dates, future, days=c["days"], paths=c["paths"], seed=seed)
                self.cache.put(key, prices)
            raw_score, raw_profit_score = score_path_summaries(prices, c["profit_pct"])
            rows.append({"ticker": ticker, "signal_date": str(frame.Date.iloc[-1].date()), "raw_score": raw_score,
                         "raw_profit_score": raw_profit_score, **metrics})
            print(f"  {number}/{len(chosen)} {ticker}: {raw_score:.4f}", flush=True)
        ranking = pd.DataFrame(rows).sort_values(
            ["raw_score", "raw_profit_score", "ticker"], ascending=[False, False, True]
        ).reset_index(drop=True)
        ranking.insert(0, "rank", range(1, len(ranking) + 1))
        temporary = saved.with_name(f".{saved.name}.{uuid4().hex}.tmp")
        try:
            ranking.to_csv(temporary, index=False)
            temporary.replace(saved)
        finally:
            temporary.unlink(missing_ok=True)
        return ranking


def run(start: pd.Timestamp, end: pd.Timestamp, capital: float, output: Path, config: dict, prices: Path, device: str) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    service = RankingService(config, prices, output, device)
    manifest = {"start": str(start.date()), "end": str(end.date()), "capital": capital, "config": config,
                "prices": str(prices.resolve()), "friction_per_side": FRICTION,
                "model_device": service.device, "model_environment_sha256": service.environment.hex(),
                "catalogue_sha256": hashlib.sha256((ROOT / "config" / CATALOGUES[config["universe"]]).read_bytes()).hexdigest(),
                "rule": "four equal distinct positions; one target sale per day; multi-hit priority uses entry raw_score"}
    manifest_file = output / "manifest.json"
    if manifest_file.exists() and json.loads(manifest_file.read_text(encoding="utf-8")) != manifest:
        raise ValueError(f"Existing output has different settings: {output}")
    manifest_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    calendar = load_frame(prices / "aapl_data.parquet").Date
    sessions = calendar[(calendar >= start) & (calendar <= end)].reset_index(drop=True)
    if sessions.empty:
        raise ValueError("No market sessions in the requested period")
    signal_date = calendar[calendar < sessions.iloc[0]].iloc[-1]
    pending = service.rank(signal_date)
    if len(pending) < 4:
        raise ValueError("Fewer than four eligible initial tickers")
    holdings: dict[str, dict] = {}
    frames: dict[str, pd.DataFrame] = {}
    ledger: list[dict] = []
    equity: list[dict] = []
    cash = capital
    for day_index, day in enumerate(sessions):
        if pending is not None:
            slots = 4 - len(holdings)
            picks = pending.loc[~pending.ticker.isin(holdings)].head(slots)
            if len(picks) < slots:
                raise ValueError(f"No distinct replacement available after {day.date()}")
            allocation = cash / slots
            for row in picks.itertuples():
                if row.ticker not in frames:
                    frames[row.ticker] = load_frame(prices / f"{row.ticker.lower()}_data.parquet").set_index("Date")
                frame = frames[row.ticker]
                if day not in frame.index:
                    raise ValueError(f"Missing entry open for {row.ticker} on {day.date()}")
                open_price = float(frame.loc[day, "Open"])
                shares = allocation / (open_price * (1 + FRICTION))
                entry = {"ticker": row.ticker, "entry_date": str(day.date()), "entry_price": open_price,
                         "entry_score_date": row.signal_date, "entry_raw_score": float(row.raw_score),
                         "shares": shares, "cost": allocation, "target_price": target_price(open_price, config["profit_pct"])}
                holdings[row.ticker] = entry
                cash -= allocation
                print(f"{day.date()} BUY {row.ticker} at {open_price:.4f} score={row.raw_score:.4f}", flush=True)
            pending = None
        hits = []
        for ticker, position in holdings.items():
            frame = frames[ticker]
            if day not in frame.index:
                continue
            bar = frame.loc[day]
            if float(bar.High) >= position["target_price"] or float(bar.Open) >= position["target_price"]:
                hits.append(position)
        if hits:
            position = sorted(hits, key=lambda p: (-p["entry_raw_score"], p["ticker"]))[0]
            ticker = position["ticker"]
            bar = frames[ticker].loc[day]
            exit_price = max(float(bar.Open), position["target_price"])
            proceeds = position["shares"] * exit_price * (1 - FRICTION)
            cash += proceeds
            ledger.append({**position, "exit_date": str(day.date()), "exit_price": exit_price,
                           "proceeds": proceeds, "net_return_pct": 100 * (proceeds / position["cost"] - 1)})
            del holdings[ticker]
            print(f"{day.date()} SELL {ticker} at {exit_price:.4f}; return {ledger[-1]['net_return_pct']:.2f}%", flush=True)
            if day_index + 1 < len(sessions):
                pending = service.rank(day)
        value = cash
        for ticker, position in holdings.items():
            history = frames[ticker].loc[:day, "Close"]
            if history.empty:
                raise ValueError(f"No closing mark for {ticker} by {day.date()}")
            value += position["shares"] * float(history.iloc[-1]) * (1 - FRICTION)
        equity.append({"date": str(day.date()), "cash": cash, "holdings": len(holdings), "liquidation_value": value})
    for position in holdings.values():
        ledger.append({**position, "exit_date": None, "exit_price": None, "proceeds": None, "net_return_pct": None})
    pd.DataFrame(ledger).to_csv(output / "trades.csv", index=False)
    pd.DataFrame(equity).to_csv(output / "equity.csv", index=False)
    summary = {"starting_capital": capital, "final_liquidation_value": equity[-1]["liquidation_value"],
               "total_return_pct": 100 * (equity[-1]["liquidation_value"] / capital - 1),
               "completed_sales": sum(row["exit_date"] is not None for row in ledger),
               "open_tickers": sorted(holdings), "final_cash": cash, "last_market_date": str(sessions.iloc[-1].date()),
               "caveats": ["Current ticker catalogue introduces survivorship bias",
                           "Daily OHLC cannot prove an intraday target fill",
                           "raw_score is an uncalibrated model path fraction"]}
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2026-01-01")
    parser.add_argument("--end", default=str(pd.Timestamp.today().date()))
    parser.add_argument("--capital", type=float, default=10000)
    parser.add_argument("--device", choices=("auto", "cpu", "cuda:0"), default="auto")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.capital <= 0 or pd.Timestamp(args.end) < pd.Timestamp(args.start):
        parser.error("capital must be positive and end must be on or after start")
    config = json.loads((ROOT / "config/kronos-scan.json").read_text(encoding="utf-8"))
    if config["universe"] != "nasdaq":
        parser.error("this portfolio study expects the Nasdaq scan")
    prices = Path(get_paths()["data"]["parquet"])
    if not prices.is_absolute():
        prices = ROOT / prices
    output = args.output or ROOT / "data/kronos/portfolio-backtests" / f"{args.start}-to-{args.end}"
    summary = run(pd.Timestamp(args.start), pd.Timestamp(args.end), args.capital, output, config, prices, args.device)
    print(json.dumps(summary, indent=2), flush=True)
    print(f"Saved results to {output}", flush=True)


if __name__ == "__main__":
    main()
