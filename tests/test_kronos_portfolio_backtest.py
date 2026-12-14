"""Portfolio accounting and the one-sale-per-day rule."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pandas as pd


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/kronos_portfolio_backtest.py"
sys.path.insert(0, str(SCRIPT.parent))
spec = importlib.util.spec_from_file_location("kronos_portfolio_backtest", SCRIPT)
assert spec and spec.loader
portfolio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(portfolio)


def test_only_highest_scored_target_hit_sells_and_other_rechecks_next_day(tmp_path, monkeypatch):
    dates = pd.to_datetime(["2025-12-31", "2026-01-02", "2026-01-05", "2026-01-06"])

    def frame(ticker):
        high = [100, 100, 100, 100]
        if ticker in {"T1", "T2"}:
            high[2] = 120
        return pd.DataFrame({"Date": dates, "Open": [100] * 4, "High": high,
                             "Low": [100] * 4, "Close": [100] * 4, "Volume": [1000] * 4})

    class FakeRankingService:
        def __init__(self, *_args):
            self.device = "cpu"
            self.environment = b"test"

        def rank(self, date):
            scores = {"T1": 0.9, "T2": 0.8, "T3": 0.7, "T4": 0.6, "T5": 0.5}
            if date == pd.Timestamp("2026-01-05"):
                scores = {"T5": 0.95, "T1": 0.9, "T2": 0.8, "T3": 0.7, "T4": 0.6}
            return pd.DataFrame({"ticker": list(scores), "raw_score": list(scores.values()),
                                 "signal_date": [str(date.date())] * 5})

    monkeypatch.setattr(portfolio, "RankingService", FakeRankingService)
    monkeypatch.setattr(portfolio, "load_frame", lambda path: frame(Path(path).name.split("_")[0].upper()))
    (tmp_path / "config").mkdir()
    (tmp_path / "config/nasdaq.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(portfolio, "ROOT", tmp_path)
    result = portfolio.run(pd.Timestamp("2026-01-01"), pd.Timestamp("2026-01-06"), 10000,
                           tmp_path / "run", {"profit_pct": 15, "universe": "nasdaq"}, tmp_path, "cpu")
    trades = pd.read_csv(tmp_path / "run/trades.csv")
    assert result["completed_sales"] == 1
    assert trades.loc[trades.ticker.eq("T1"), "exit_date"].iloc[0] == "2026-01-05"
    assert pd.isna(trades.loc[trades.ticker.eq("T2"), "exit_date"].iloc[0])
    assert trades.loc[trades.ticker.eq("T5"), "entry_date"].iloc[0] == "2026-01-06"
    assert result["final_liquidation_value"] > 10000
