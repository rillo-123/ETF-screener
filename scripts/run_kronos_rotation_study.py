"""Run the locked 2025 rotation presets with one shared forecast cache."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, fields
from pathlib import Path
import sys

import pandas as pd
import torch

from kronos_reinvest_backtest import (
    ROOT, RankingService, Rules, atomic_csv, atomic_json, load_frame, parse_arguments, simulate,
)
from ETF_screener.kronos_history import lock_kronos_file


PRESETS = ROOT / "config/backtests/2025-rotation"
STUDY = ROOT / "data/kronos/studies/2025-rotation"
EXPORT = ROOT / "data/exports/backtests/optimization/2025-rotation"
VARIANTS = ("no-rotation", "weekly-rotation", "four-hit-rotation")
# These engine revisions reproduce the locked study with the new options disabled.
COMPATIBLE_ENGINE_DIGESTS = {
    "1ebc2dd8ff1d887cdee581cc4a6490775303f576cc2f5baafb61c59a3fbd4ec4":
        "676de74875dce4f9662a3eff742665b180a1b1c3714452d2ff6fb5623a6cceaa",
    "8da99eefd54d79e59c79f39684b9b4380bf09e9459c27c15d89dc61c91f2522c":
        "676de74875dce4f9662a3eff742665b180a1b1c3714452d2ff6fb5623a6cceaa",
}


def load_plan():
    configs = {label: parse_arguments(["--settings", str(PRESETS / f"{label}.json")])[1]
               for label in VARIANTS}
    baseline = configs[VARIANTS[0]]
    variant_options = {"output", "settings", "weekly_rotation", "rotation_gap_pct"}
    common = {key: value for key, value in vars(baseline).items() if key not in variant_options}
    for label, config in configs.items():
        if {key: value for key, value in vars(config).items() if key not in variant_options} != common:
            raise ValueError(f"{label} differs from the locked common settings")
    if len({config.output.resolve() for config in configs.values()}) != len(configs):
        raise ValueError("The study presets must use distinct output directories")
    ranking = json.loads((ROOT / baseline.ranking_settings).read_text(encoding="utf-8"))
    ranking.update(universe="nasdaq", profit_pct=baseline.target_pct,
                   exact_signal_date=True, allow_empty_ranking=True)
    for name, value in (
        ("days", baseline.forecast_sessions), ("paths", baseline.paths),
        ("max_stocks", baseline.max_candidates),
    ):
        if value is not None:
            ranking[name] = value
    prices = (ROOT / baseline.prices).resolve()
    if not (prices / "nasdaq.json").is_file() or not (prices / "aapl_data.parquet").is_file():
        raise ValueError("The locked price snapshot must contain the Nasdaq catalogue and calendar")
    return configs, baseline, ranking, prices


def run_study():
    configs, baseline, ranking, prices = load_plan()
    torch.set_num_threads(baseline.cpu_threads)
    torch.set_num_interop_threads(1)
    STUDY.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)

    with lock_kronos_file(STUDY / "study.json"):
        service = RankingService(ranking, prices, STUDY, baseline.device,
                                 catalogue_path=prices / "nasdaq.json")
        identity = {
            "presets": {label: json.loads((PRESETS / f"{label}.json").read_text(encoding="utf-8"))
                        for label in VARIANTS},
            "ranking_config": ranking,
            "model_environment": service.environment.hex(),
            "catalogue_digest": hashlib.sha256((prices / "nasdaq.json").read_bytes()).hexdigest(),
            "engine_digest": hashlib.sha256(
                (ROOT / "scripts/kronos_reinvest_backtest.py").read_bytes()
            ).hexdigest(),
        }
        manifest = STUDY / "manifest.json"
        if manifest.is_file():
            saved_identity = json.loads(manifest.read_text(encoding="utf-8"))
            compatible_identity = {
                **identity, "engine_digest": COMPATIBLE_ENGINE_DIGESTS.get(identity["engine_digest"]),
            }
            if (saved_identity != identity and
                    (compatible_identity["engine_digest"] is None or saved_identity != compatible_identity)):
                raise ValueError("The 2025 study settings or engine changed")
        else:
            atomic_json(manifest, identity)

        rows = []
        rotations = []
        start, end = pd.Timestamp(baseline.start), pd.Timestamp(baseline.end)
        for label, config in configs.items():
            output = (ROOT / config.output).resolve()
            output.mkdir(parents=True, exist_ok=True)
            rules = Rules(**{field.name: getattr(config, field.name) for field in fields(Rules)})
            saved_rules = asdict(rules)
            if rules.min_position_size is None:
                del saved_rules["min_position_size"]
            if rules.profit_giveback_pct is None:
                del saved_rules["profit_giveback_pct"]
                del saved_rules["profit_trail_activation_pct"]
            run_identity = {"study": str(STUDY), "rules": saved_rules, "ranking_config": ranking}
            run_manifest = output / "manifest.json"
            if run_manifest.exists():
                if json.loads(run_manifest.read_text(encoding="utf-8")) != run_identity:
                    raise ValueError(f"Existing output belongs to another run: {output}")
            else:
                if any((output / name).exists() for name in ("checkpoint.json", "summary.json", "trades.csv")):
                    raise ValueError(f"Existing backtest output has no study manifest: {output}")
                atomic_json(run_manifest, run_identity)

            print(f"START {label}: {start.date()} through {end.date()}", flush=True)
            with (output / "run.log").open("a", encoding="utf-8", buffering=1) as log:
                # The variant log follows its own progress while the service log tracks the study.
                from contextlib import redirect_stdout

                with redirect_stdout(log):
                    print(f"BACKTEST {label}: {start.date()} to {end.date()}", flush=True)
                    summary = simulate(start, end, prices, output, service.rank, rules)
            equity = pd.read_csv(output / "equity.csv").query("phase == 'close'")
            trades = pd.read_csv(output / "trades.csv")
            swaps = trades.loc[trades["exit_reason"].eq("rotation")]
            rotations.extend({"variant": label, **row} for row in swaps.to_dict("records"))
            rows.append({
                "variant": label, "return_pct": summary["total_return_pct"],
                "max_drawdown_pct": summary["max_drawdown_pct"],
                "mean_cash_pct": float((100 * equity["cash"] / equity["closing_value"]).mean()),
                "completed_sales": summary["completed_sales"], "rotation_sales": len(swaps),
                "final_cash": summary["final_cash"], "last_session": summary["last_session"],
            })
            rotate_fields = [
                "variant", "exit_date", "ticker", "replacement_ticker", "incumbent_raw_score",
                "replacement_raw_score", "rotation_gap_pct",
            ]
            atomic_csv(EXPORT / "comparison.csv", pd.DataFrame(rows), index=False, float_format="%.4f")
            atomic_csv(EXPORT / "rotations.csv", pd.DataFrame(rotations, columns=rotate_fields),
                       index=False, float_format="%.6f")
            print(f"DONE {label}: {summary['total_return_pct']:+.2f}%", flush=True)
        print(f"Study complete: {EXPORT}", flush=True)


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        configs, baseline, ranking, prices = load_plan()
        calendar = load_frame(prices / "aapl_data.parquet").Date
        sessions = calendar[calendar.between(baseline.start, baseline.end)]
        print(f"Validated {len(configs)} variants, {len(sessions)} sessions, "
              f"{sum(day.weekday() == 0 for day in sessions)} open Mondays, "
              f"{ranking['paths']} paths.")
    else:
        run_study()
