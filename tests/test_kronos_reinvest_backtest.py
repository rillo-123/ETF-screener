from pathlib import Path
import sys

import pandas as pd
import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import kronos_reinvest_backtest as backtest


DATES = pd.to_datetime(["2025-12-31", "2026-01-02", "2026-01-05", "2026-01-06"])


def bars(**changes):
    frame = pd.DataFrame({
        "Date": DATES, "Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0,
    })
    for column, values in changes.items():
        frame[column] = values
    return frame


def ranking(date, symbols):
    return pd.DataFrame({
        "ticker": symbols, "signal_date": date.date().isoformat(), "raw_score": .25,
    })


def test_only_new_winner_bought_and_columns_record_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(backtest, "load_frame", lambda _: bars())
    scanned = []

    def rank(date):
        scanned.append(date)
        winner = "BBB" if date == DATES[2] else "AAA"
        return ranking(date, [winner, "OTHER"])

    publish_dir = tmp_path / "published"
    publish_dir.mkdir()
    published_csv = publish_dir / "backtest-holdings.csv"
    result = backtest.simulate(DATES[1], DATES[-1], tmp_path, tmp_path, rank,
                               backtest.Rules(fee_bps=0), holdings_export=published_csv)
    trades = pd.read_csv(tmp_path / "trades.csv")
    equity = pd.read_csv(tmp_path / "equity.csv")
    holdings = pd.read_csv(tmp_path / "holdings.csv", index_col="slot")
    assert published_csv.read_bytes() == (tmp_path / "holdings.csv").read_bytes()
    assert scanned == list(DATES[:3])
    assert trades.ticker.tolist() == ["AAA", "BBB"]
    assert trades.entry_date.tolist() == ["2026-01-02", "2026-01-06"]
    assert trades.cost.tolist() == pytest.approx([10_000, 10_000])
    assert holdings.columns.tolist() == [
        "2026-01-02 BUY AAA", "2026-01-06 BUY BBB", "2026-01-06 LIQUIDATE",
    ]
    assert holdings.iloc[:-1, 0].dropna().tolist() == ["AAA"]
    assert holdings.iloc[:-1, 1].dropna().tolist() == ["AAA", "BBB"]
    assert holdings.iloc[:-1, 2].dropna().tolist() == ["AAA (END)", "BBB (END)"]
    assert holdings.iloc[-1].astype(float).tolist() == pytest.approx([100_000] * 3)
    assert len(holdings) == 11
    assert equity.cash.tolist() == pytest.approx([100_000, 90_000, 90_000, 100_000])
    assert (publish_dir / "backtest-holdings-equity.csv").read_bytes() == (
        tmp_path / "equity.csv"
    ).read_bytes()
    assert result["positions_remaining"] == 0


def test_reinvested_profit_raises_next_purchase_limit(tmp_path, monkeypatch):
    quotes = {"aaa": bars(High=[101, 116, 101, 101])}
    monkeypatch.setattr(backtest, "load_frame",
                        lambda path: quotes.get(path.name.split("_")[0], bars()))

    def rank(date):
        return ranking(date, ["AAA"] if date == DATES[0] else ["BBB"])

    result = backtest.simulate(DATES[1], DATES[-1], tmp_path, tmp_path, rank,
                               backtest.Rules(fee_bps=0))
    trades = pd.read_csv(tmp_path / "trades.csv").set_index("ticker")
    holdings = pd.read_csv(tmp_path / "holdings.csv", index_col="slot")
    assert holdings.columns.tolist() == [
        "2026-01-02 BUY AAA", "2026-01-02 SELL", "2026-01-05 BUY BBB", "2026-01-06 LIQUIDATE",
    ]
    assert holdings["2026-01-02 SELL"].iloc[0] == "AAA (T)"
    assert trades.at["AAA", "exit_reason"] == "target"
    assert trades.at["BBB", "cost"] == pytest.approx(10_150)
    assert result["final_cash"] == pytest.approx(101_500)


def test_daily_value_uses_close_even_without_holdings_changes(tmp_path, monkeypatch):
    quotes = bars(High=[101, 105, 107, 107], Close=[100, 104, 106, 106])
    monkeypatch.setattr(backtest, "load_frame", lambda _: quotes)
    rules = backtest.Rules(fee_bps=15)
    backtest.simulate(DATES[1], DATES[-1], tmp_path, tmp_path,
                      lambda date: ranking(date, ["AAA"]), rules)
    equity = pd.read_csv(tmp_path / "equity.csv")
    shares = 10_000 / (100 * (1 + rules.friction))
    expected = [100_000, 90_000 + 104 * shares, 90_000 + 106 * shares,
                90_000 + 106 * shares * (1 - rules.friction)]
    assert equity.closing_value.tolist() == pytest.approx(expected, abs=.005)
    assert equity.phase.tolist() == ["starting_cash", "close", "close", "close"]
    holdings = pd.read_csv(tmp_path / "holdings.csv", index_col="slot")
    assert holdings.columns.tolist() == ["2026-01-02 BUY AAA", "2026-01-06 LIQUIDATE"]
    assert float(holdings.iloc[-1, 0]) == pytest.approx(expected[1], abs=.005)
    legacy_equity = equity.iloc[1].drop("closing_value").to_dict()
    assert backtest.closing_value(legacy_equity, rules.friction) == pytest.approx(expected[1], abs=.01)


def test_calendar_expiry_and_fixed_tickets(tmp_path, monkeypatch):
    monkeypatch.setattr(backtest, "load_frame", lambda _: bars())
    result = backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path, lambda date: ranking(date, ["AAA", "BBB"]),
        backtest.Rules(max_positions=2, position_size=1000, holding_days=3, fee_bps=0),
    )
    trades = pd.read_csv(tmp_path / "trades.csv")
    assert set(trades.loc[trades.exit_reason.eq("time"), "exit_date"]) == {"2026-01-05"}
    assert trades.cost.tolist() == [1000, 1000]
    assert result["final_cash"] == 100_000


def test_gap_and_missing_last_quote(tmp_path, monkeypatch):
    def load(path):
        if path.name.startswith("aaa"):
            return bars(Open=[100, 100, 90, 100], Low=[99, 99, 89, 99])
        if path.name.startswith("bbb"):
            return bars().iloc[:-1]
        return bars()

    monkeypatch.setattr(backtest, "load_frame", load)
    result = backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path,
        lambda day: ranking(day, ["AAA"] if day == DATES[0] else ["BBB"]),
        backtest.Rules(max_positions=2, fee_bps=0),
    )
    trades = pd.read_csv(tmp_path / "trades.csv").set_index("ticker")
    assert trades.at["AAA", "exit_price"] == 90
    assert trades.at["AAA", "exit_reason"] == "stop"
    assert trades.at["BBB", "exit_reason"] == "end_last_mark"
    assert result["stale_mark_liquidations"] == 1
    assert result["positions_remaining"] == 0


def test_resume_does_not_repeat_completed_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(backtest, "load_frame", lambda _: bars(High=[101, 120, 101, 101]))

    def interrupted(date):
        if date == DATES[1]:
            raise RuntimeError("stopped mid-run")
        return ranking(date, ["AAA"])

    args = DATES[1], DATES[-1], tmp_path, tmp_path
    rules = backtest.Rules(max_positions=1, fee_bps=0)
    with pytest.raises(RuntimeError, match="stopped"):
        backtest.simulate(*args, interrupted, rules)
    result = backtest.simulate(*args, lambda date: ranking(date, ["AAA"]), rules)
    trades = pd.read_csv(tmp_path / "trades.csv")
    assert trades.entry_date.tolist() == ["2026-01-02", "2026-01-05"]
    assert result["final_cash"] == pytest.approx(115_000)
    holdings = pd.read_csv(tmp_path / "holdings.csv")
    assert holdings.columns.tolist().count("2026-01-02 BUY AAA") == 1


def test_settings_json_and_command_line_overrides(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(
        '{"capital": 75000, "paths": 32, "max_positions": 7, "position_size": null}',
        encoding="utf-8",
    )
    _, args = backtest.parse_arguments(["--settings", str(settings), "--capital", "90000"])
    assert args.capital == 90_000
    assert args.paths == 32
    assert args.max_positions == 7
    assert args.position_size is None


def test_trailing_stop_tracks_prior_profitable_closes(tmp_path, monkeypatch):
    quotes = bars(
        Open=[100, 100, 108, 104], High=[101, 114, 110, 106],
        Low=[99, 98, 103, 100], Close=[100, 112, 106, 102],
    )
    monkeypatch.setattr(backtest, "load_frame", lambda _: quotes)
    backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path, lambda date: ranking(date, ["AAA"]),
        backtest.Rules(fee_bps=0, trailing_drawdown_pct=10),
    )
    trade = pd.read_csv(tmp_path / "trades.csv").iloc[0]
    assert trade["exit_reason"] == "trailing_stop"
    assert trade["exit_date"] == "2026-01-06"
    assert trade["peak_profitable_close"] == 112
    assert trade["exit_price"] == pytest.approx(100.80)


def test_trailing_stop_does_not_weaken_initial_stop_or_limit_gap_loss():
    position = {"stop_price": 95, "target_price": 115, "peak_profitable_close": 102}
    bar = pd.Series({"Open": 100, "Low": 94, "High": 104, "Close": 98})
    rules = backtest.Rules(trailing_drawdown_pct=10)
    assert backtest.fill_exit(bar, position, False, rules) == (95, "stop")
    position["peak_profitable_close"] = 112
    bar["Open"] = 99
    assert backtest.fill_exit(bar, position, False, rules) == (99, "trailing_stop")


def test_profit_giveback_uses_net_break_even_and_still_fills_gaps_at_open():
    rules = backtest.Rules(profit_giveback_pct=30)
    shares = 100
    break_even = 100.0
    position = {
        "stop_price": 95.0, "target_price": None, "shares": shares,
        "cost": break_even * shares * (1 - rules.friction), "peak_profitable_close": 101.99,
    }
    assert backtest.effective_stop(position, rules) == (95.0, "stop")
    position["peak_profitable_close"] = 102
    stop, reason = backtest.effective_stop(position, rules)
    assert stop == pytest.approx(101.4)
    assert reason == "trailing_stop"
    position["peak_profitable_close"] = 106
    bar = pd.Series({"Open": 105, "Low": 104})
    stop, reason = backtest.fill_exit(bar, position, False, rules)
    assert stop == pytest.approx(104.2)
    assert reason == "trailing_stop"
    bar["Open"] = 99
    assert backtest.fill_exit(bar, position, False, rules) == (99, "trailing_stop")


def test_default_trailing_stop_can_be_disabled_for_baseline():
    _, default = backtest.parse_arguments([])
    _, baseline = backtest.parse_arguments(["--trailing-drawdown-pct", "0"])
    assert default.trailing_drawdown_pct == 10
    assert baseline.trailing_drawdown_pct == 0


def test_settings_reject_unknown_keys(tmp_path, capsys):
    settings = tmp_path / "settings.json"
    settings.write_text('{"capital_dollars": 50000}', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        backtest.parse_arguments(["--settings", str(settings)])
    assert exc.value.code == 2
    assert "Unknown backtest settings: capital_dollars" in capsys.readouterr().err


def test_monday_schedule_marks_every_close_but_trades_only_mondays(tmp_path, monkeypatch):
    dates = pd.to_datetime([
        "2026-01-02", "2026-01-05", "2026-01-06", "2026-01-09", "2026-01-12",
        "2026-01-16", "2026-01-20", "2026-01-23", "2026-01-26", "2026-01-27",
    ])
    history = pd.DataFrame({
        "Date": dates, "Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0,
    })
    ticker_prices = history.copy()
    ticker_prices.loc[2, ["Low", "Close"]] = [90, 92]
    monkeypatch.setattr(backtest, "load_frame",
                        lambda path: ticker_prices if path.name.startswith("aaa") else history)
    screened = []

    def rank(date):
        screened.append(date)
        return ranking(date, ["AAA"])

    summary = backtest.simulate(
        pd.Timestamp("2026-01-03"), dates[-1], tmp_path, tmp_path, rank,
        backtest.Rules(fee_bps=0, trade_schedule="monday"),
    )
    trades = pd.read_csv(tmp_path / "trades.csv")
    equity = pd.read_csv(tmp_path / "equity.csv").query("phase == 'close'")
    assert screened == [pd.Timestamp("2026-01-02"), pd.Timestamp("2026-01-09")]
    assert trades.entry_date.tolist() == ["2026-01-05"]
    assert trades.exit_date.tolist() == ["2026-01-26"]
    assert trades.exit_reason.tolist() == ["end"]
    assert equity.loc[equity.date.eq("2026-01-06"), "closing_value"].iloc[0] == 99_200
    assert equity.iloc[-1]["date"] == "2026-01-27"
    assert equity.iloc[-1]["positions"] == 0
    assert summary["liquidation_date"] == "2026-01-26"


def test_opening_batch_filters_zero_scores_and_keeps_later_single_winner(tmp_path, monkeypatch):
    monkeypatch.setattr(backtest, "load_frame", lambda _: bars())

    def rank(date):
        if date == DATES[0]:
            return ranking(date, ["AAA", "BBB", "ZERO"]).assign(raw_score=[.7, .2, 0])
        return ranking(date, ["CCC", "DDD"]).assign(raw_score=[.6, .4])

    backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path, rank,
        backtest.Rules(fee_bps=0, initial_buy_all_positive=True),
    )
    trades = pd.read_csv(tmp_path / "trades.csv")
    assert trades.ticker.tolist() == ["AAA", "BBB", "CCC"]
    assert trades.entry_date.tolist() == ["2026-01-02", "2026-01-02", "2026-01-05"]
    assert trades.cost.tolist() == [10_000] * 3
    holdings = pd.read_csv(tmp_path / "holdings.csv")
    assert holdings.columns.tolist() == [
        "slot", "2026-01-02 BUY AAA, BBB", "2026-01-05 BUY CCC", "2026-01-06 LIQUIDATE",
    ]


def test_opening_batch_waits_for_positive_scores_and_stops_at_slot_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(backtest, "load_frame", lambda _: bars())

    def rank(date):
        scores = [0, 0, 0] if date == DATES[0] else [.5, .4, .3]
        return ranking(date, ["AAA", "BBB", "CCC"]).assign(raw_score=scores)

    backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path, rank,
        backtest.Rules(max_positions=2, fee_bps=0, initial_buy_all_positive=True),
    )
    trades = pd.read_csv(tmp_path / "trades.csv")
    assert trades.ticker.tolist() == ["AAA", "BBB"]
    assert trades.entry_date.tolist() == ["2026-01-05"] * 2
    assert trades.cost.tolist() == [50_000] * 2
    _, args = backtest.parse_arguments(["--no-initial-buy-all-positive"])
    assert not args.initial_buy_all_positive


def test_profit_refill_uses_full_tickets_and_skips_held_and_zero_profit(tmp_path, monkeypatch):
    quotes = {"aaa": bars(High=[101, 116, 101, 101])}
    monkeypatch.setattr(backtest, "load_frame",
                        lambda path: quotes.get(path.name.split("_")[0], bars()))
    scanned = []

    def rank(date):
        scanned.append(date)
        if date == DATES[0]:
            return ranking(date, ["ZERO", "AAA", "BBB", "CCC"]).assign(
                raw_score=[.9, 0, .2, .1], raw_profit_score=[0, .3, .2, .1],
            )
        return ranking(date, ["BBB", "CCC", "DDD"]).assign(raw_profit_score=[.3, .2, .1])

    backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path, rank,
        backtest.Rules(capital=25_000, max_positions=3, position_size=10_000,
                       fee_bps=0, fill_slots_on_positive_profit=True),
    )
    trades = pd.read_csv(tmp_path / "trades.csv")
    equity = pd.read_csv(tmp_path / "equity.csv").query("phase == 'close'")
    assert scanned == [DATES[0], DATES[1]]
    assert trades.ticker.tolist() == ["AAA", "BBB", "CCC"]
    assert trades.entry_date.tolist() == ["2026-01-02", "2026-01-02", "2026-01-05"]
    assert trades.cost.tolist() == [10_000] * 3
    assert equity.cash.tolist() == pytest.approx([16_500, 6_500, 26_500])


@pytest.mark.parametrize("capital, refills", [(15_000, False), (17_000, True)])
def test_split_cash_respects_minimum_on_opening_and_refill(tmp_path, monkeypatch, capital, refills):
    stop_quotes = bars(Low=[99, 90, 99, 99])
    monkeypatch.setattr(backtest, "load_frame",
                        lambda path: stop_quotes if path.name.startswith("aaa") else bars())

    def rank(date):
        if date == DATES[0]:
            return ranking(date, ["AAA", "BBB", "CCC", "DDD"]).assign(raw_profit_score=0.2)
        return ranking(date, ["BBB", "ZERO", "DDD", "EEE"]).assign(
            raw_score=[.3, 0, .2, .1], raw_profit_score=[.3, .2, 0, .1],
        )

    backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path, rank,
        backtest.Rules(capital=capital, max_positions=4, fee_bps=0,
                       min_position_size=5_000, take_profit=False),
    )
    trades = pd.read_csv(tmp_path / "trades.csv").set_index("ticker")
    assert trades.index.tolist() == (["AAA", "BBB", "CCC", "DDD"] if refills else ["AAA", "BBB", "CCC"])
    assert trades.loc[["AAA", "BBB", "CCC"], "cost"].tolist() == pytest.approx([capital / 3] * 3)
    if refills:
        assert trades.at["DDD", "cost"] == pytest.approx(capital / 3 * .95)
    assert set(trades.exit_reason) == {"stop", "end"}


@pytest.mark.parametrize("eligible, count, entry_cost, remaining", [
    (3, 3, 15_000, 55_000),
    (12, 10, 10_000, 0),
])
def test_split_cash_respects_position_cap_and_slot_limit(
        tmp_path, monkeypatch, eligible, count, entry_cost, remaining):
    monkeypatch.setattr(backtest, "load_frame", lambda _: bars())
    symbols = [f"STOCK{i}" for i in range(eligible)]
    backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path, lambda date: ranking(date, symbols),
        backtest.Rules(min_position_size=5_000, position_size=15_000, take_profit=False),
    )
    trades = pd.read_csv(tmp_path / "trades.csv")
    equity = pd.read_csv(tmp_path / "equity.csv").query("phase == 'close'")
    assert trades.ticker.tolist() == symbols[:count]
    assert trades.cost.tolist() == [entry_cost] * count
    assert equity.iloc[0]["cash"] == remaining


def test_no_take_profit_keeps_position_after_target_then_allows_trailing_exit(tmp_path, monkeypatch):
    quotes = bars(
        Open=[100, 100, 119, 111], High=[101, 125, 122, 114],
        Low=[99, 99, 117, 105], Close=[100, 120, 118, 108],
    )
    monkeypatch.setattr(backtest, "load_frame", lambda _: quotes)
    backtest.simulate(
        DATES[1], DATES[-1], tmp_path, tmp_path, lambda date: ranking(date, ["AAA"]),
        backtest.Rules(fee_bps=0, take_profit=False, trailing_drawdown_pct=10),
    )
    trade = pd.read_csv(tmp_path / "trades.csv").iloc[0]
    assert trade["exit_reason"] == "trailing_stop"
    assert trade["exit_date"] == "2026-01-06"
    assert trade["exit_price"] == 108


@pytest.mark.parametrize("weekly, gap, rotates", [(True, 0, True), (True, 30, True),
                                                 (True, 31, False), (False, 0, False)])
def test_weekly_rotation_spreads_opening_cash_and_upgrades_worst(tmp_path, monkeypatch, weekly, gap, rotates):
    dates = pd.to_datetime([
        "2026-01-02", "2026-01-05", "2026-01-09", "2026-01-12",
        "2026-01-23", "2026-01-26",
    ])
    history = pd.DataFrame({
        "Date": dates, "Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0,
    })
    weak = history.copy()
    weak.loc[2, ["Low", "Close"]] = [98, 98]
    weak.loc[3, ["Open", "Low"]] = [98, 98]
    monkeypatch.setattr(backtest, "load_frame",
                        lambda path: weak if path.name.startswith("aaa") else history)

    def rank(date):
        if date == dates[0]:
            return ranking(date, ["AAA", "BBB", "ZERO"]).assign(
                raw_score=[.7, .6, .5], raw_profit_score=[.3, .2, 0],
            )
        return ranking(date, ["CCC", "BBB", "AAA"]).assign(
            raw_score=[.8, .6, .5], raw_profit_score=[.2, .2, .2],
        )

    backtest.simulate(
        pd.Timestamp("2026-01-03"), dates[-1], tmp_path, tmp_path, rank,
        backtest.Rules(fee_bps=0, trade_schedule="monday", max_positions=3,
                       fill_slots_on_positive_profit=True, take_profit=False,
                       holding_days=0, full_opening_allocation=True,
                       weekly_rotation=weekly, rotation_gap_pct=gap),
    )
    trades = pd.read_csv(tmp_path / "trades.csv").set_index("ticker")
    assert trades.at["AAA", "cost"] == 50_000
    assert trades.at["BBB", "cost"] == 50_000
    if rotates:
        assert trades.at["AAA", "exit_reason"] == "rotation"
        assert trades.at["AAA", "exit_date"] == "2026-01-12"
        assert trades.at["AAA", "rotation_gap_pct"] == pytest.approx(30)
        assert trades.at["CCC", "cost"] == 49_000
        holdings = pd.read_csv(tmp_path / "holdings.csv", index_col="slot")
        assert "AAA (ROT)" in holdings["2026-01-12 SELL ROTATION"].tolist()
    else:
        assert trades.at["AAA", "exit_reason"] == "end"
        assert "CCC" not in trades.index
