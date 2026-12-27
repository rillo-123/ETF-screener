"""Compare portfolio settings using frozen prices and existing Kronos rankings."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from kronos_reinvest_backtest import Rules, atomic_csv, atomic_json, load_frame, simulate


def signal_dates(calendar, start, end):
    """Return all Monday entry signals, including ones the baseline did not need."""
    sessions = [
        (calendar[index - 1], day)
        for index, day in enumerate(calendar)
        if index and start <= day <= end and day.weekday() == 0
    ]
    if len(sessions) < 2:
        raise ValueError("Each comparison window needs at least two open Mondays")
    return [signal for signal, _ in sessions[:-1]]


def run_replay(window, prices, rankings, rules, *, rotation_audit=None):
    with TemporaryDirectory(prefix="kronos-settings-") as directory, redirect_stdout(io.StringIO()):
        output = Path(directory)
        summary = simulate(*window, prices, output, rankings.__getitem__, rules)
        equity = pd.read_csv(output / "equity.csv").query("phase == 'close'")
        trades = pd.read_csv(output / "trades.csv")
        if rotation_audit is not None:
            rotation_audit.extend(trades.loc[trades["exit_reason"].eq("rotation")].to_dict("records"))
        return {
            "target_pct": rules.target_pct,
            "take_profit": rules.take_profit,
            "weekly_rotation": rules.weekly_rotation,
            "rotation_gap_pct": rules.rotation_gap_pct,
            "return_pct": summary["total_return_pct"],
            "max_drawdown_pct": summary["max_drawdown_pct"],
            "completed_sales": summary["completed_sales"],
            "target_sales": int(trades["exit_reason"].eq("target").sum()),
            "rotation_sales": int(trades["exit_reason"].eq("rotation").sum()),
            "mean_cash_pct": float((100 * equity["cash"] / equity["closing_value"]).mean()),
            "final_cash": summary["final_cash"],
            "liquidation_date": summary["liquidation_date"],
        }


def compare(source, output, tuning, validation, take_profit_pcts=None, no_take_profit=False,
            weekly_rotation=False, rotation_gap_pct=None):
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    baseline = Rules(**manifest["rules"])
    if baseline.trade_schedule != "monday":
        raise ValueError("This comparison expects a Monday backtest")
    if not tuning[0] <= tuning[1] < validation[0] <= validation[1]:
        raise ValueError("Use chronological, separate tuning and validation windows")
    prices = source / "inputs"
    calendar = load_frame(prices / "aapl_data.parquet").Date.tolist()
    signals = {
        *signal_dates(calendar, *tuning), *signal_dates(calendar, *validation),
    }
    rankings = {}
    for signal in sorted(signals):
        path = source / "rankings" / f"{signal.date()}.csv"
        if not path.is_file():
            raise ValueError(f"Missing forecast ranking: {path}")
        rankings[signal] = pd.read_csv(path)

    variants = [
        ("baseline", baseline),
        ("stop_4", replace(baseline, stop_pct=4)),
        ("stop_6", replace(baseline, stop_pct=6)),
        ("trail_8", replace(baseline, trailing_drawdown_pct=8)),
        ("trail_12", replace(baseline, trailing_drawdown_pct=12)),
        ("hold_21", replace(baseline, holding_days=21)),
        ("hold_42", replace(baseline, holding_days=42)),
    ]
    if take_profit_pcts is not None:
        targets = sorted(set(take_profit_pcts))
        if any(not math.isfinite(target) or target <= 0 for target in targets):
            raise ValueError("Take-profit percentages must be finite and positive")
        variants = [("baseline", baseline), *(
            (f"target_{target:g}", replace(baseline, target_pct=target))
            for target in targets if target != baseline.target_pct
        )]
        if len(variants) < 2:
            raise ValueError("Include at least one take-profit alternative")
    elif no_take_profit:
        if not baseline.take_profit:
            raise ValueError("The source run already disables the target exit")
        variants = [("baseline", baseline), ("no_target", replace(baseline, take_profit=False))]
    elif weekly_rotation:
        variants = [("baseline", baseline), ("weekly_rotation", replace(
            baseline, take_profit=False, holding_days=0, weekly_rotation=True,
        ))]
        if rotation_gap_pct is not None:
            if not 0 < rotation_gap_pct <= 100:
                raise ValueError("Rotation gap must be greater than zero and at most 100")
            variants.append(("rotation_with_gap", replace(
                variants[1][1], rotation_gap_pct=rotation_gap_pct,
            )))
    audit = []

    def replay(label, rules, window, period):
        rotations = []
        metrics = run_replay(window, prices, rankings, rules, rotation_audit=rotations)
        audit.extend({"period": period, "variant": label, **trade} for trade in rotations)
        return metrics

    candidates = []
    for label, rules in variants:
        candidates.append({
            "variant": label, "stop_pct": rules.stop_pct,
            "trailing_drawdown_pct": rules.trailing_drawdown_pct,
            "holding_days": rules.holding_days,
            **replay(label, rules, tuning, "tuning"),
        })
    # Keep the existing rules on a tie, then prefer the smaller drawdown.
    candidates.sort(key=lambda row: (
        -row["return_pct"], row["variant"] != "baseline", row["max_drawdown_pct"],
    ))
    winner = candidates[0]["variant"]
    selected_rules = dict(variants)[winner]
    validation_variants = [("baseline", baseline)]
    if no_take_profit or weekly_rotation:
        validation_variants = variants
    elif winner != "baseline":
        validation_variants.append((winner, selected_rules))
    validation_rows = [
        {"variant": label, **replay(label, rules, validation, "validation")}
        for label, rules in validation_variants
    ]
    output.mkdir(parents=True, exist_ok=False)
    atomic_csv(output / "tuning.csv", pd.DataFrame(candidates), index=False, float_format="%.4f")
    atomic_csv(output / "validation.csv", pd.DataFrame(validation_rows), index=False, float_format="%.4f")
    if weekly_rotation:
        fields = ["period", "variant", "exit_date", "ticker", "replacement_ticker",
                  "incumbent_raw_score", "replacement_raw_score", "rotation_gap_pct"]
        atomic_csv(output / "rotations.csv", pd.DataFrame(audit, columns=fields),
                   index=False, float_format="%.6f")
    details = {
        "source": str(source.resolve()), "variants_tested": len(variants),
        "tuning_window": [str(date.date()) for date in tuning],
        "validation_window": [str(date.date()) for date in validation],
        "selected_on_tuning_window": winner,
        "forecast_settings": {
            name: manifest["ranking_config"][name]
            for name in ("paths", "lookback", "days", "universe")
        },
        "selection_metric": "highest ending cash in the tuning window",
        "notes": [
            "Both windows start in cash and liquidate on their last eligible Monday.",
            ("Rotation uses the saved ranks and only upgrades the weakest holding if both scores are known."
             if weekly_rotation else
             "Only the sell target changes. Rankings retain the original forecast target."
             if take_profit_pcts is not None or no_take_profit
             else "Only existing forecasts are used. Target, entry, sizing and fees stay fixed."),
            "This is a retrospective, short validation window.",
        ],
    }
    atomic_json(output / "summary.json", details)
    return details


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tuning", nargs=2, type=pd.Timestamp, required=True, metavar=("START", "END"))
    parser.add_argument("--validation", nargs=2, type=pd.Timestamp, required=True, metavar=("START", "END"))
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument("--take-profit-pcts", type=float, nargs="+",
                        help="Compare sell targets against the baseline using saved rankings")
    targets.add_argument("--no-take-profit", action="store_true",
                         help="Compare the baseline with exits that have no sell target")
    targets.add_argument("--weekly-rotation", action="store_true",
                         help="Compare full opening allocation and rotation without target or calendar exits")
    parser.add_argument("--rotation-gap-pct", type=float,
                        help="Also test weekly rotation with a minimum score advantage")
    args = parser.parse_args()
    if args.rotation_gap_pct is not None and not args.weekly_rotation:
        parser.error("--rotation-gap-pct requires --weekly-rotation")
    print(json.dumps(compare(args.source, args.output, args.tuning, args.validation,
                             args.take_profit_pcts, args.no_take_profit,
                             args.weekly_rotation, args.rotation_gap_pct), indent=2))


if __name__ == "__main__":
    main()
