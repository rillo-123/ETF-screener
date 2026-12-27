"""Backtest a Nasdaq portfolio that reinvests sale proceeds in ranked stocks."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

import pandas as pd
import torch

from kronos_portfolio_backtest import ROOT, RankingService, load_frame, target_price
from ETF_screener.config_loader import get_paths, sqlite_price_database
from ETF_screener.kronos_candidates import TICKER_RE
from ETF_screener.kronos_history import lock_kronos_file


DEFAULT_SETTINGS = ROOT / "config/kronos-reinvest-backtest.json"
EXIT_CODES = {
    "target": "T", "stop": "SL", "trailing_stop": "TS",
    "time": "TIME", "end": "END", "end_last_mark": "END*", "rotation": "ROT",
}
SETTINGS_KEYS = {
    "start", "end", "capital", "max_positions", "position_size", "initial_buy_all_positive", "target_pct",
    "stop_pct", "trailing_drawdown_pct", "holding_days", "holding_unit", "trade_schedule",
    "fee_bps", "paths",
    "forecast_sessions", "max_candidates", "device", "cpu_threads", "prices",
    "output", "holdings_csv",
    "fill_slots_on_positive_profit", "take_profit", "weekly_rotation", "rotation_gap_pct",
    "full_opening_allocation", "min_position_size", "ranking_settings",
    "profit_giveback_pct", "profit_trail_activation_pct",
}


@dataclass(frozen=True)
class Rules:
    capital: float = 100_000
    max_positions: int = 10
    position_size: float | None = None
    target_pct: float = 15
    stop_pct: float = 5
    holding_days: int = 30
    holding_unit: str = "calendar"
    fee_bps: float = 15
    trailing_drawdown_pct: float = 0
    trade_schedule: str = "daily"
    initial_buy_all_positive: bool = False
    fill_slots_on_positive_profit: bool = False
    take_profit: bool = True
    weekly_rotation: bool = False
    rotation_gap_pct: float = 0
    full_opening_allocation: bool = False
    min_position_size: float | None = None
    profit_giveback_pct: float | None = None
    profit_trail_activation_pct: float = 2

    @property
    def friction(self):
        return self.fee_bps / 10_000


def atomic_json(path, value):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)



def atomic_csv(path, table, **options):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        table.to_csv(temporary, **options)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def publish_holdings(path, changes, max_positions, closing_values, trades):
    exits_by_date = defaultdict(list)
    for trade in trades:
        code = EXIT_CODES.get(trade["exit_reason"], trade["exit_reason"])
        key = (trade["exit_date"], trade["exit_reason"] == "rotation")
        exits_by_date[key].append(f"{trade['ticker']} ({code})")
    columns = {}
    for event in changes:
        label = event["label"]
        date, action, *_ = label.split()
        tickers = list(event["tickers"])
        if action in {"SELL", "LIQUIDATE"}:
            tickers.extend(exits_by_date[date, label.endswith(" SELL ROTATION")])
        if tickers:
            columns[label] = pd.Series(tickers, dtype="object")
    table = pd.DataFrame(columns, index=range(max_positions))
    table.index = range(1, max_positions + 1)
    if columns:
        table.loc["Closing portfolio value (USD)"] = [
            f"{closing_values[label.split(' ', 1)[0]]:.2f}" for label in columns
        ]
    atomic_csv(path, table, index_label="slot")


def equity_export_for(holdings_path):
    return holdings_path.with_name(f"{holdings_path.stem}-equity.csv")


def closing_value(row, friction):
    # Older checkpoints saved equity after deducting a hypothetical sell fee.
    if "closing_value" in row:
        return row["closing_value"]
    return row["cash"] + (row["equity"] - row["cash"]) / (1 - friction)

def effective_stop(position, rules):
    stop_price = position["stop_price"]
    peak = position.get("peak_profitable_close")
    if peak is None:
        return stop_price, "stop"

    if rules.profit_giveback_pct is not None:
        break_even = position["cost"] / (position["shares"] * (1 - rules.friction))
        if peak >= break_even * (1 + rules.profit_trail_activation_pct / 100):
            protected = peak - (peak - break_even) * rules.profit_giveback_pct / 100
            return protected, "trailing_stop"
    elif rules.trailing_drawdown_pct:
        trailing_stop = peak * (1 - rules.trailing_drawdown_pct / 100)
        if trailing_stop > stop_price:
            return trailing_stop, "trailing_stop"
    return stop_price, "stop"


def fill_exit(bar, position, timed_out, rules):
    """Opening gaps fill at the open. Use the stop first if both intraday hit."""
    stop_price, stop_reason = effective_stop(position, rules)
    if bar.Open <= stop_price:
        return float(bar.Open), stop_reason
    target = position["target_price"]
    if target is not None and bar.Open >= target:
        return float(bar.Open), "target"
    if bar.Low <= stop_price:
        return stop_price, stop_reason
    if target is not None and bar.High >= target:
        return target, "target"
    if timed_out:
        return float(bar.Close), "time"
    return None


def usable_bar(history, day):
    if day not in history.index:
        return None
    bar = history.loc[day]
    if not all(math.isfinite(bar[column]) and bar[column] > 0
               for column in ("Open", "High", "Low", "Close")):
        return None
    return bar


def simulate(start, end, prices, output, rank, rules: Rules, *, holdings_export=None, calendar=None):
    """Checkpoint after each simulated session and resume from the following one."""
    if calendar is None:
        calendar = load_frame(prices / "aapl_data.parquet").Date
    entries = calendar[(calendar >= start) & (calendar <= end)].tolist()
    prior = calendar[calendar < start]
    if not entries or prior.empty:
        raise ValueError("Need requested market sessions and a price bar before the start date")
    trade_days = {day for day in entries if rules.trade_schedule == "daily" or day.weekday() == 0}
    if not trade_days:
        raise ValueError("The requested period has no trading sessions on the selected schedule")
    liquidation_day = max(trade_days)
    if end > calendar.iloc[-1]:
        print(f"Requested end is beyond the snapshot. Ending at {entries[-1].date()}.", flush=True)

    checkpoint = output / "checkpoint.json"
    if checkpoint.exists():
        state = json.loads(checkpoint.read_text(encoding="utf-8"))
    else:
        state = {"cash": rules.capital, "holdings": {}, "trades": [], "equity": [], "holdings_changes": []}
    index = len(state["equity"])
    if [row["date"] for row in state["equity"]] != [day.date().isoformat() for day in entries[:index]]:
        raise ValueError("Checkpoint does not match the available market sessions")
    holdings, ledger, equity = (state[key] for key in ("holdings", "trades", "equity"))
    changes = state["holdings_changes"]
    holdings_csv = output / "holdings.csv"
    equity_csv = output / "equity.csv"
    external_export = holdings_export is not None and holdings_export != holdings_csv

    def export_holdings():
        closing_values = {row["date"]: closing_value(row, rules.friction) for row in equity}
        publish_holdings(holdings_csv, changes, rules.max_positions, closing_values, ledger)
        if external_export:
            publish_holdings(holdings_export, changes, rules.max_positions, closing_values, ledger)

    def export_equity():
        rows = [{
            "date": start.date().isoformat(), "phase": "starting_cash", "cash": rules.capital,
            "positions": 0, "equity": rules.capital, "closing_value": rules.capital,
        }]
        rows.extend({
            **row, "phase": "close", "closing_value": closing_value(row, rules.friction),
        } for row in equity)
        frame = pd.DataFrame(rows)
        atomic_csv(equity_csv, frame, index=False, float_format="%.2f")
        if external_export:
            atomic_csv(equity_export_for(holdings_export), frame, index=False, float_format="%.2f")

    export_equity()
    export_holdings()
    cash = state["cash"]
    minimum_size = rules.min_position_size
    split_cash = minimum_size is not None
    fixed_ticket = None
    if rules.fill_slots_on_positive_profit and not split_cash:
        fixed_ticket = rules.position_size or 10_000
    if index:
        print(f"Resuming after {equity[-1]['date']} ({index}/{len(entries)} sessions).", flush=True)
    frames = {}

    def history(ticker):
        if ticker not in frames:
            frames[ticker] = load_frame(prices / f"{ticker.lower()}_data.parquet").set_index("Date")
        return frames[ticker]

    def opening_price(ticker, day):
        frame = history(ticker)
        if day in frame.index:
            price = float(frame.at[day, "Open"])
            if math.isfinite(price) and price > 0:
                return price
        return None

    def sell(ticker, date, exit_price, reason):
        nonlocal cash
        position = holdings.pop(ticker)
        proceeds = position["shares"] * exit_price * (1 - rules.friction)
        cash += proceeds
        trade = {
            **position, "exit_date": date, "exit_price": exit_price, "exit_reason": reason,
            "proceeds": proceeds, "net_return_pct": 100 * (proceeds / position["cost"] - 1),
        }
        ledger.append(trade)
        print(f"{date} SELL {ticker} {reason} at ${exit_price:.4f}, net {trade['net_return_pct']:+.2f}%, proceeds ${proceeds:,.2f}", flush=True)
        return proceeds

    def buy(row, date, index, entry, budget):
        nonlocal cash
        holdings[row.ticker] = {
            "ticker": row.ticker, "entry_date": date, "entry_index": index,
            "signal_date": row.signal_date, "entry_raw_score": float(row.raw_score),
            "entry_price": entry, "shares": budget / (entry * (1 + rules.friction)), "cost": budget,
            "target_price": target_price(entry, rules.target_pct, rules.friction) if rules.take_profit else None,
            "stop_price": target_price(entry, -rules.stop_pct, rules.friction),
            "last_close": entry, "mark_date": date,
        }
        if hasattr(row, "raw_profit_score") and math.isfinite(float(row.raw_profit_score)):
            holdings[row.ticker]["entry_raw_profit_score"] = float(row.raw_profit_score)
        cash -= budget
        print(f"{date} BUY {row.ticker} at ${entry:.4f}, cost ${budget:,.2f}", flush=True)

    for index in range(index, len(entries)):
        day = entries[index]
        date = day.date().isoformat()
        last_day = day == liquidation_day
        can_trade = day in trade_days
        signal_day = entries[index - 1] if index else prior.iloc[-1]
        free_slots = rules.max_positions - len(holdings)
        previous_change_count = len(changes)
        first_allocation = (
            (rules.weekly_rotation or rules.full_opening_allocation) and not holdings and not ledger
        )
        can_enter = free_slots and cash > 1e-8 and (
            first_allocation or fixed_ticket is None or cash + 1e-8 >= fixed_ticket
        ) and (minimum_size is None or cash >= minimum_size)
        review = rules.weekly_rotation and bool(holdings)
        if (can_trade and (can_enter or review)
                and (not last_day or rules.trade_schedule == "daily")):
            print(f"{date} SCREEN using {signal_day.date()} close; {free_slots} open slots, cash ${cash:,.2f}", flush=True)
            opening_batch = rules.initial_buy_all_positive and not holdings and not ledger
            ranked = rank(signal_day)
            signal = signal_day.date().isoformat()
            bought = []
            rotated_out = None

            if review:
                current_scores = {
                    row.ticker: float(row.raw_score) for row in ranked.itertuples()
                    if row.signal_date == signal and math.isfinite(float(row.raw_score))
                }
                worst = min(holdings, key=lambda ticker: (
                    holdings[ticker]["shares"] * holdings[ticker]["last_close"]
                    * (1 - rules.friction) / holdings[ticker]["cost"], ticker,
                ))
                incumbent = holdings[worst]
                outgoing_price = opening_price(worst, day)
                stop, _ = effective_stop(incumbent, rules)
                if (worst in current_scores and incumbent["mark_date"] == signal
                        and outgoing_price is not None and outgoing_price > stop):
                    for row in ranked.itertuples():
                        score_gap = (
                            current_scores.get(row.ticker, float("-inf")) - current_scores[worst]
                        )
                        if (row.ticker in holdings or row.signal_date != signal
                                or score_gap <= 0 or score_gap * 100 + 1e-10 < rules.rotation_gap_pct
                                or not math.isfinite(float(row.raw_profit_score))
                                or row.raw_profit_score <= 0):
                            continue
                        entry = opening_price(row.ticker, day)
                        if entry is None:
                            continue
                        proceeds = sell(worst, date, outgoing_price, "rotation")
                        ledger[-1].update(
                            replacement_ticker=row.ticker, incumbent_raw_score=current_scores[worst],
                            replacement_raw_score=current_scores[row.ticker],
                            rotation_gap_pct=score_gap * 100,
                        )
                        changes.append({"label": f"{date} SELL ROTATION", "tickers": list(holdings)})
                        buy(row, date, index, entry, proceeds)
                        rotated_out = worst
                        bought.append(row.ticker)
                        break

            candidates = (
                ranked if split_cash or first_allocation or opening_batch or fixed_ticket is not None
                else ranked.head(1)
            )
            use_full_ticket = fixed_ticket is not None and not first_allocation
            if minimum_size is not None:
                free_slots = min(free_slots, int(cash // minimum_size))
            picks = []
            seen = set(holdings)
            if rotated_out is not None:
                seen.add(rotated_out)
            for row in candidates.itertuples():
                if len(picks) == free_slots or (
                    use_full_ticket and cash + 1e-8 < (len(picks) + 1) * fixed_ticket
                ) or cash <= 1e-8:
                    break
                score = float(row.raw_score)
                if (row.ticker in seen or row.signal_date != signal
                        or not math.isfinite(score)
                        or (score <= 0 and (split_cash or (fixed_ticket is None and opening_batch)))):
                    continue
                if not split_cash and (first_allocation or use_full_ticket):
                    profit_score = float(row.raw_profit_score)
                    if not math.isfinite(profit_score) or profit_score <= 0:
                        continue
                entry = opening_price(row.ticker, day)
                if entry is not None:
                    picks.append((row, entry))
                    seen.add(row.ticker)
            if picks:
                budget = (
                    cash / len(picks) if split_cash or first_allocation
                    else fixed_ticket if use_full_ticket else cash / free_slots
                )
                if rules.position_size is not None and (
                    split_cash or (not first_allocation and not use_full_ticket)
                ):
                    budget = min(budget, rules.position_size)
                for row, entry in picks:
                    buy(row, date, index, entry, budget)
                    bought.append(row.ticker)
            if bought:
                if abs(cash) < 1e-8:
                    cash = 0.0
                changes.append({"label": f"{date} BUY {', '.join(bought)}",
                                "tickers": list(holdings)})

        sales = []
        for ticker, position in list(holdings.items()):
            bar = usable_bar(history(ticker), day)
            if bar is not None:
                position["last_close"] = float(bar.Close)
                position["mark_date"] = date
            if rules.holding_unit == "sessions":
                timed_out = index - position["entry_index"] + 1 >= rules.holding_days
            else:
                timed_out = (day - pd.Timestamp(position["entry_date"])).days >= rules.holding_days
            fill = (
                fill_exit(bar, position, bool(rules.holding_days and timed_out), rules)
                if can_trade and bar is not None else None
            )
            if fill is None and last_day:
                fill = (position["last_close"], "end" if bar is not None else "end_last_mark")
            if fill is None:
                # Today's closing price can first affect tomorrow's stop.
                if ((rules.trailing_drawdown_pct or rules.profit_giveback_pct is not None) and bar is not None
                        and position["shares"] * float(bar.Close) * (1 - rules.friction)
                        > position["cost"]):
                    position["peak_profitable_close"] = max(
                        float(bar.Close), position.get("peak_profitable_close", 0.0)
                    )
                continue
            exit_price, reason = fill
            sell(ticker, date, exit_price, reason)
            sales.append(ticker)

        if sales:
            label = f"{date} LIQUIDATE" if last_day else f"{date} SELL"
            changes.append({"label": label, "tickers": list(holdings)})

        market_value = sum(p["shares"] * p["last_close"] for p in holdings.values())
        value = cash + market_value * (1 - rules.friction)
        equity.append({
            "date": date, "cash": cash, "positions": len(holdings), "equity": value,
            "closing_value": cash + market_value,
        })
        state["cash"] = cash
        atomic_json(checkpoint, state)
        export_equity()
        if len(changes) != previous_change_count:
            export_holdings()
        print(f"{date} CLOSE {index + 1}/{len(entries)} equity=${value:,.2f} cash=${cash:,.2f} positions={len(holdings)}", flush=True)

    trades = pd.DataFrame(ledger) if ledger else pd.DataFrame(columns=[
        "ticker", "entry_date", "entry_price", "cost", "exit_date", "exit_price",
        "exit_reason", "proceeds", "net_return_pct",
    ])
    trades.to_csv(output / "trades.csv", index=False)
    values = pd.Series([rules.capital, *(row["equity"] for row in equity)])
    summary = {
        "requested_start": start.date().isoformat(), "requested_end": end.date().isoformat(),
        "first_session": entries[0].date().isoformat(), "last_session": entries[-1].date().isoformat(),
        "trade_schedule": rules.trade_schedule, "liquidation_date": liquidation_day.date().isoformat(),
        "snapshot_ends_before_requested_end": bool(end > calendar.iloc[-1]),
        "starting_capital": rules.capital, "final_cash": cash,
        "total_return_pct": 100 * (cash / rules.capital - 1),
        "max_drawdown_pct": 100 * (1 - (values / values.cummax()).min()),
        "completed_sales": len(ledger), "positions_remaining": len(holdings),
        "stale_mark_liquidations": sum(row["exit_reason"] == "end_last_mark" for row in ledger),
        "caveats": [
            "Current Nasdaq catalogue may omit historical members and delisted securities.",
            "Daily OHLC cannot determine the order of intraday fills. A bar touching both thresholds uses the stop.",
            "Missing final quotes use the most recent mark and are reported separately.",
            "Kronos raw scores are model path fractions.",
        ],
    }
    atomic_json(output / "summary.json", summary)
    return summary


def freeze_inputs(source, output):
    """Copy the eligible data sources once so refreshes cannot alter a resumed study."""
    final = output / "inputs"
    if final.exists():
        return final
    staging = output / f".inputs-{uuid4().hex}"
    staging.mkdir()
    try:
        catalogue_path = source / "nasdaq.json"
        if not catalogue_path.is_file():
            catalogue_path = ROOT / "config/nasdaq.json"
        shutil.copy2(catalogue_path, staging / "nasdaq.json")
        catalogue = json.loads((staging / "nasdaq.json").read_text(encoding="utf-8"))
        symbols = {str(symbol).upper() for symbol in catalogue}
        symbols.add("AAPL")
        database = sqlite_price_database(source)
        for symbol in sorted(symbols):
            if not TICKER_RE.fullmatch(symbol):
                continue
            path = source / f"{symbol.lower()}_data.parquet"
            if database is not None:
                frame = load_frame(database, database_ticker=symbol)
                if not frame.empty:
                    frame.to_parquet(staging / path.name, index=False)
                continue
            try:
                before = path.stat()
            except FileNotFoundError:
                continue
            shutil.copy2(path, staging / path.name)
            after = path.stat()
            if (before.st_mtime_ns, before.st_size, before.st_ino) != (
                    after.st_mtime_ns, after.st_size, after.st_ino):
                raise RuntimeError(f"Prices changed during snapshot: {path}. Retry after refresh.")
        staging.replace(final)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return final


def parse_arguments(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    settings_parser = argparse.ArgumentParser(add_help=False)
    settings_parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS,
                                 help="Backtest settings JSON. Explicit flags override its values.")
    parser = argparse.ArgumentParser(description=__doc__, parents=[settings_parser])
    parser.add_argument("--start", default="2026-01-01")
    parser.add_argument("--end", default="2026-12-31")
    parser.add_argument("--capital", type=float, default=100_000)
    parser.add_argument("--max-positions", type=int, default=10)
    parser.add_argument("--initial-buy-all-positive", action=argparse.BooleanOptionalAction,
                        default=False, help="Fill opening slots with positive raw scores")
    parser.add_argument("--fill-slots-on-positive-profit", action=argparse.BooleanOptionalAction,
                        default=False, help="Fill open slots with positive profit scores using full tickets")
    parser.add_argument("--position-size", type=float, help="Optional dollar cap per entry, applied after dividing cash by open slots")
    parser.add_argument("--min-position-size", type=float,
                        help="Split cash across new positive raw-score positions with at least this much per buy")
    parser.add_argument("--target-pct", type=float, default=15)
    parser.add_argument("--take-profit", action=argparse.BooleanOptionalAction, default=True,
                        help="Enable the target exit while keeping the forecast target")
    parser.add_argument("--stop-pct", type=float, default=5)
    parser.add_argument("--trailing-drawdown-pct", type=float, default=0,
                        help="Trail the highest profitable close by this percentage (0 disables)")
    parser.add_argument("--profit-giveback-pct", type=float,
                        help="Trail by this percentage of peak net profit instead of price drawdown")
    parser.add_argument("--profit-trail-activation-pct", type=float, default=2,
                        help="Minimum net closing gain before the profit-giveback stop activates")
    parser.add_argument("--holding-days", type=int, default=30, help="Holding deadline (0 disables)")
    parser.add_argument("--weekly-rotation", action=argparse.BooleanOptionalAction, default=False,
                        help="Allocate opening cash across qualifiers and review the weakest holding on Mondays")
    parser.add_argument("--full-opening-allocation", action=argparse.BooleanOptionalAction,
                        default=False, help="Split all opening cash across positive-profit candidates")
    parser.add_argument("--rotation-gap-pct", type=float, default=0,
                        help="Minimum raw-score advantage for a swap in percentage points")
    parser.add_argument("--holding-unit", choices=("calendar", "sessions"), default="calendar")
    parser.add_argument("--trade-schedule", choices=("daily", "monday"), default="daily")
    parser.add_argument("--fee-bps", type=float, default=15, help="Trading friction per side in basis points")
    parser.add_argument("--paths", type=int, help="Kronos paths per ranked ticker")
    parser.add_argument("--forecast-sessions", type=int, help="Kronos look-ahead in trading sessions")
    parser.add_argument("--max-candidates", type=int, help="Maximum screened candidates sent to Kronos per signal date")
    parser.add_argument("--ranking-settings", type=Path, default=ROOT / "config/kronos-scan.json",
                        help="Base screener and forecast JSON")
    parser.add_argument("--device", choices=("auto", "cpu", "cuda:0"), default="cpu")
    parser.add_argument("--cpu-threads", type=int, default=4)
    parser.add_argument("--prices", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--holdings-csv", type=Path, help="Also publish holdings to this CSV")
    parser.add_argument("--background", action="store_true", help="Detach and append progress to run.log")
    if "-h" in argv or "--help" in argv:
        parser.parse_args(argv)
    settings_path = settings_parser.parse_known_args(argv)[0].settings
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        parser.error(f"Cannot read backtest settings {settings_path}: {exc}")
    if not isinstance(settings, dict):
        parser.error("Backtest settings must be a JSON object")
    unknown = settings.keys() - SETTINGS_KEYS
    if unknown:
        parser.error(f"Unknown backtest settings: {', '.join(sorted(unknown))}")
    configured = []
    for key, value in settings.items():
        if value is None:
            continue
        if key in {"initial_buy_all_positive", "fill_slots_on_positive_profit", "take_profit",
                   "weekly_rotation", "full_opening_allocation"}:
            if type(value) is not bool:
                parser.error(f"Backtest setting {key} must be true or false")
            flag = key.replace("_", "-")
            configured.append(f"--{flag}" if value else f"--no-{flag}")
            continue
        if type(value) not in (int, float, str):
            parser.error(f"Backtest setting {key} must be a number, string, or null")
        configured.append(f"--{key.replace('_', '-')}={value}")
    return parser, parser.parse_args([*configured, *argv])


def main():
    parser, args = parse_arguments()
    try:
        start, end = (pd.Timestamp(value).normalize() for value in (args.start, args.end))
    except ValueError as exc:
        parser.error(str(exc))
    if pd.isna(start) or pd.isna(end) or start.tz is not None or end.tz is not None or start > end:
        parser.error("Use valid start and end dates in chronological order")
    numeric = (args.capital, args.target_pct, args.stop_pct, args.fee_bps,
               args.trailing_drawdown_pct)
    if (not all(math.isfinite(x) for x in numeric) or args.capital <= 0
            or args.target_pct <= 0 or not 0 < args.stop_pct < 100
            or not 0 <= args.trailing_drawdown_pct < 100
            or not 0 <= args.fee_bps < 10_000 or args.max_positions <= 0
            or args.holding_days < 0 or args.cpu_threads <= 0
            or (args.weekly_rotation and args.trade_schedule != "monday")
            or not 0 <= args.rotation_gap_pct <= 100
            or (args.rotation_gap_pct and not args.weekly_rotation)
            or (args.position_size is not None and
                (not math.isfinite(args.position_size) or not 0 < args.position_size <= args.capital))
            or (args.paths is not None and args.paths < 1)
            or (args.forecast_sessions is not None and args.forecast_sessions < 1)
            or (args.max_candidates is not None and args.max_candidates < 1)):
        parser.error("Check capital, position size, holding period, thresholds, fees, paths, and thread limits")
    if args.min_position_size is not None and (
        not 0 < args.min_position_size <= (args.position_size or args.capital) or args.weekly_rotation
    ):
        parser.error("--min-position-size must be positive, fit within the position cap or starting capital, "
                     "and be used with rotation disabled")
    if args.profit_giveback_pct is not None and (
        not 0 < args.profit_giveback_pct < 100
        or not math.isfinite(args.profit_trail_activation_pct) or args.profit_trail_activation_pct <= 0
        or args.trailing_drawdown_pct
    ):
        parser.error("Use a profit giveback between 0 and 100, a positive activation threshold, "
                     "and --trailing-drawdown-pct 0")
    rules = Rules(
        capital=args.capital, max_positions=args.max_positions, position_size=args.position_size,
        target_pct=args.target_pct, stop_pct=args.stop_pct, holding_days=args.holding_days,
        holding_unit=args.holding_unit, fee_bps=args.fee_bps,
        trailing_drawdown_pct=args.trailing_drawdown_pct, trade_schedule=args.trade_schedule,
        initial_buy_all_positive=args.initial_buy_all_positive,
        fill_slots_on_positive_profit=args.fill_slots_on_positive_profit,
        take_profit=args.take_profit, weekly_rotation=args.weekly_rotation,
        rotation_gap_pct=args.rotation_gap_pct,
        full_opening_allocation=args.full_opening_allocation,
        min_position_size=args.min_position_size,
        profit_giveback_pct=args.profit_giveback_pct,
        profit_trail_activation_pct=args.profit_trail_activation_pct,
    )
    output = (args.output or ROOT / "data/kronos/reinvest-backtests" /
              f"{start.date()}-to-{end.date()}").resolve()
    holdings_export = args.holdings_csv.resolve() if args.holdings_csv else None
    if holdings_export is not None and (
        holdings_export.suffix.lower() != ".csv" or not holdings_export.parent.is_dir()
        or (holdings_export.parent == output and holdings_export.name != "holdings.csv")
    ):
        parser.error("--holdings-csv must be a CSV in an existing folder or be the run's holdings.csv")
    output.mkdir(parents=True, exist_ok=True)
    if args.background:
        import os
        options = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
                   if os.name == "nt" else {"start_new_session": True})
        command = [sys.executable, "-u", str(Path(__file__).resolve()),
                   *(arg for arg in sys.argv[1:] if arg != "--background")]
        with (output / "run.log").open("a", encoding="utf-8") as log:
            worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                      stderr=subprocess.STDOUT, **options)
        print(f"Started background process {worker.pid}. Progress: {output / 'run.log'}", flush=True)
        return

    config = json.loads((ROOT / args.ranking_settings).read_text(encoding="utf-8"))
    config.update(universe="nasdaq", profit_pct=args.target_pct, exact_signal_date=True,
                  allow_empty_ranking=True)
    if args.forecast_sessions is not None:
        config["days"] = args.forecast_sessions
    if args.paths is not None:
        config["paths"] = args.paths
    if args.max_candidates is not None:
        config["max_stocks"] = args.max_candidates
    prices = args.prices or Path(get_paths()["data"]["parquet"])
    prices = (ROOT / prices).resolve()
    torch.set_num_threads(args.cpu_threads)
    torch.set_num_interop_threads(1)
    with lock_kronos_file(output / "backtest.json"):
        manifest_path = output / "manifest.json"
        saved_rules = asdict(rules)
        if not rules.trailing_drawdown_pct:
            # Keep disabled runs compatible with checkpoints created before trailing stops.
            del saved_rules["trailing_drawdown_pct"]
        if rules.trade_schedule == "daily":
            del saved_rules["trade_schedule"]
        if not rules.initial_buy_all_positive:
            del saved_rules["initial_buy_all_positive"]
        if not rules.fill_slots_on_positive_profit:
            del saved_rules["fill_slots_on_positive_profit"]
        if rules.take_profit:
            del saved_rules["take_profit"]
        if not rules.weekly_rotation:
            del saved_rules["weekly_rotation"]
        if not rules.rotation_gap_pct:
            del saved_rules["rotation_gap_pct"]
        if not rules.full_opening_allocation:
            del saved_rules["full_opening_allocation"]
        if rules.min_position_size is None:
            del saved_rules["min_position_size"]
        if rules.profit_giveback_pct is None:
            del saved_rules["profit_giveback_pct"]
            del saved_rules["profit_trail_activation_pct"]
        identity = {
            "version": 2, "start": start.isoformat(), "end": end.isoformat(), "rules": saved_rules,
            "ranking_config": config, "price_source": str(prices),
            "device": args.device, "cpu_threads": args.cpu_threads,
            "holdings_export": str(holdings_export) if holdings_export else None,
        }
        if manifest_path.exists() and json.loads(manifest_path.read_text(encoding="utf-8")) != identity:
            raise ValueError("This output directory belongs to a run with different inputs or settings.")
        if not manifest_path.exists():
            if holdings_export is not None and (holdings_export.exists() or (
                    holdings_export.parent != output and equity_export_for(holdings_export).exists())):
                raise ValueError(f"Holdings export already exists: {holdings_export}")
            if any((output / name).exists() for name in (
                    "inputs", "checkpoint.json", "rankings", "summary.json", "trades.csv", "equity.csv", "holdings.csv")):
                raise ValueError("This output already contains backtest files without a matching manifest.")
            atomic_json(manifest_path, identity)
        print(f"BACKTEST {start.date()} to {end.date()} in {output}", flush=True)
        snapshot = freeze_inputs(prices, output)
        if not (snapshot / "aapl_data.parquet").exists():
            raise ValueError("Snapshot requires AAPL prices for the Nasdaq session calendar.")
        service = RankingService(config, snapshot, output, args.device, catalogue_path=snapshot / "nasdaq.json")
        model_file = output / "model.json"
        model = {"device": service.device, "fingerprint": service.environment.hex()}
        if model_file.exists() and json.loads(model_file.read_text(encoding="utf-8")) != model:
            raise ValueError("The forecasting model or runtime changed. Use a new output directory.")
        if not model_file.exists():
            atomic_json(model_file, model)
        summary = simulate(start, end, snapshot, output, service.rank, rules,
                           holdings_export=holdings_export)
        print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
