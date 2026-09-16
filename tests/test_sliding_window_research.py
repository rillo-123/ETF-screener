import pandas as pd
import pytest

from ETF_screener.dslx import DSLXInterpreter
from ETF_screener.sliding_window_research import (
    ENTRY_MATCH_CACHE,
    EntryMatchCache,
    PreparedFrameCache,
    RESEARCH_FEATURE_COLUMNS,
    analyze_ticker_windows,
    build_research_pattern_analysis,
    calculate_research_rates,
    prepare_research_frame,
)
from ETF_screener.slope import log_regression_trend


def _frame(tail: list[float]) -> pd.DataFrame:
    close = [100.0] * 249 + [float(value) for value in tail]
    return pd.DataFrame(
        {
            "Date": pd.date_range("2020-01-01", periods=len(close), freq="B"),
            "Close": close,
        }
    )


def test_dslx_entries_gate_window_starts_and_resume_at_matching_dmin():
    frame = _frame([100, 90, 80, 85, 110, 115])
    frame["Open"] = frame["Close"] + 1
    frame.loc[[249, 251, 252], "Open"] = frame.loc[[249, 251, 252], "Close"] - 1
    frame["High"] = frame[["Open", "Close"]].max(axis=1) + 1
    frame["Low"] = frame[["Open", "Close"]].min(axis=1) - 1
    frame["Volume"] = 1000
    interpreter = DSLXInterpreter(
        "strategy green {\n"
        '  candles timeframe "1d" as regular\n'
        "  scan latest\n"
        "  candle trigger { when => is_green }\n"
        "  entrystruct { trigger }\n"
        "  exitstruct { pass }\n"
        "}\n"
    )

    rows, stats = analyze_ticker_windows(
        "abc",
        frame,
        target_return_pct=20,
        max_window_days=2,
        history_years=None,
        entry_interpreter=interpreter,
        entry_strategy="green",
    )

    assert stats["entry_matches"] == 3  # scan latest is ignored for history.
    assert stats["failed_windows"] == 1
    assert stats["successful_windows"] == 1
    assert rows["start_date"].tolist() == [
        frame.loc[249, "Date"].strftime("%Y-%m-%d"),
        frame.loc[251, "Date"].strftime("%Y-%m-%d"),
    ]
    assert rows["entry_strategy"].tolist() == ["green", "green"]
    assert rows.iloc[1]["days_to_target"] == 2


def test_entry_match_index_is_reused_across_targets_without_reusing_outcomes():
    frame = _frame([100, 90, 80, 85, 110, 115])
    frame["Open"] = frame["Close"] + 1
    frame.loc[[249, 251, 252], "Open"] = frame.loc[[249, 251, 252], "Close"] - 1
    frame["High"] = frame[["Open", "Close"]].max(axis=1) + 1
    frame["Low"] = frame[["Open", "Close"]].min(axis=1) - 1
    frame["Volume"] = 1000
    interpreter = DSLXInterpreter(
        "strategy green {\n"
        "  candle trigger { when => is_green }\n"
        "  entrystruct { trigger }\n"
        "  exitstruct { pass }\n"
        "}\n"
    )
    kwargs = {
        "max_window_days": 2,
        "history_years": None,
        "entry_interpreter": interpreter,
    }
    ENTRY_MATCH_CACHE.clear()
    try:
        _, first_stats = analyze_ticker_windows(
            "abc", frame, target_return_pct=20, **kwargs
        )
        reused_rows, reused_stats = analyze_ticker_windows(
            "abc", frame, target_return_pct=10, **kwargs
        )
        ENTRY_MATCH_CACHE.clear()
        fresh_rows, fresh_stats = analyze_ticker_windows(
            "abc", frame, target_return_pct=10, **kwargs
        )
    finally:
        ENTRY_MATCH_CACHE.clear()

    assert first_stats["entry_cache_misses"] == 1
    assert reused_stats["entry_cache_hits"] == 1
    assert fresh_stats["entry_cache_misses"] == 1
    pd.testing.assert_frame_equal(reused_rows, fresh_rows)
    assert reused_stats["successful_windows"] == fresh_stats["successful_windows"]
    assert reused_stats["failed_windows"] == fresh_stats["failed_windows"]


def test_entry_match_index_invalidates_same_date_candle_changes():
    frame = _frame([100, 110, 120])
    frame["Open"] = frame["Close"] + 1
    frame.loc[249, "Open"] = 99
    frame["High"] = frame[["Open", "Close"]].max(axis=1) + 1
    frame["Low"] = frame[["Open", "Close"]].min(axis=1) - 1
    frame["Volume"] = 1000
    interpreter = DSLXInterpreter(
        "strategy green {\n"
        "  candle trigger { when => is_green }\n"
        "  entrystruct { trigger }\n"
        "  exitstruct { pass }\n"
        "}\n"
    )
    ENTRY_MATCH_CACHE.clear()
    try:
        _, first = analyze_ticker_windows(
            "abc",
            frame,
            target_return_pct=10,
            max_window_days=1,
            history_years=None,
            entry_interpreter=interpreter,
        )
        corrected = frame.copy()
        corrected.loc[249, "Open"] = 101
        _, second = analyze_ticker_windows(
            "abc",
            corrected,
            target_return_pct=10,
            max_window_days=1,
            history_years=None,
            entry_interpreter=interpreter,
        )
        changed_strategy = DSLXInterpreter(
            "strategy red {\n"
            "  candle trigger { when => is_red }\n"
            "  entrystruct { trigger }\n"
            "  exitstruct { pass }\n"
            "}\n"
        )
        _, third = analyze_ticker_windows(
            "abc",
            frame,
            target_return_pct=10,
            max_window_days=1,
            history_years=None,
            entry_interpreter=changed_strategy,
        )
    finally:
        ENTRY_MATCH_CACHE.clear()

    assert first["entry_matches"] == 1
    assert second["entry_matches"] == 0
    assert second["entry_cache_misses"] == 1
    assert third["entry_cache_misses"] == 1


def test_entry_match_cache_is_bounded_and_returns_isolated_observations():
    cache = EntryMatchCache(max_entries=2)
    keys = [(f"ABC{index}", "strategy", str(index), 0) for index in range(3)]
    cache.put(keys[0], [249], {249: {"entry_trigger_close": 100.0}})
    cached = cache.get(keys[0])
    assert cached is not None
    cached[1][249]["entry_trigger_close"] = 1.0
    assert cache.get(keys[0])[1][249]["entry_trigger_close"] == 100.0
    cache.put(keys[1], [250], {250: {}})
    cache.put(keys[2], [251], {251: {}})
    assert len(cache) == 2
    assert cache.get(keys[0]) is None


def test_dslx_research_reports_tickers_without_required_candle_fields():
    interpreter = DSLXInterpreter(
        "strategy green {\n"
        "  candle trigger { when => is_green }\n"
        "  entrystruct { trigger }\n"
        "  exitstruct { pass }\n"
        "}\n"
    )
    rows, stats = analyze_ticker_windows(
        "abc",
        _frame([100, 110, 120]),
        target_return_pct=10,
        max_window_days=2,
        history_years=None,
        entry_interpreter=interpreter,
    )

    assert rows.empty
    assert stats["tickers_missing_entry_data"] == 1


def test_dslx_research_keeps_entry_headers_without_matches():
    frame = _frame([100, 110, 120])
    frame["Open"] = frame["Close"]
    frame["High"] = frame["Close"] + 1
    frame["Low"] = frame["Close"] - 1
    frame["Volume"] = 1000
    interpreter = DSLXInterpreter(
        "strategy impossible {\n"
        "  candle trigger { when => close > 1000000 }\n"
        "  entrystruct { trigger }\n"
        "  exitstruct { pass }\n"
        "}\n"
    )

    rows, stats = analyze_ticker_windows(
        "abc",
        frame,
        target_return_pct=10,
        max_window_days=2,
        history_years=None,
        entry_interpreter=interpreter,
    )

    assert rows.empty
    assert stats["entry_matches"] == 0
    assert "entry_trigger_date" in rows.columns
    assert "entry_trigger_close" in rows.columns


def test_full_dslx_entrystruct_waits_for_later_candle_and_binds_earlier_reference():
    frame = _frame([100, 110, 120])
    frame["Open"] = frame["Close"] + 1
    frame.loc[250, "Open"] = 109
    frame["High"] = frame[["Open", "Close"]].max(axis=1) + 1
    frame["Low"] = frame[["Open", "Close"]].min(axis=1) - 1
    frame["Volume"] = 1000
    interpreter = DSLXInterpreter.from_program(
        "strategy reversal {\n"
        "  candle pullback { when => is_red }\n"
        "  candle recovery { when => is_green && recovery.close > pullback.close }\n"
        "  entrystruct { pullback recovery at recovery.close }\n"
        "  exitstruct { pass }\n"
        "}\n"
        "let matches = reversal.run()\n"
        "matches.show()\n"
    )
    rows, stats = analyze_ticker_windows(
        "abc",
        frame,
        target_return_pct=10,
        max_window_days=1,
        history_years=None,
        entry_interpreter=interpreter,
        entry_strategy="reversal",
    )

    assert stats["entry_matches"] == 1
    assert rows.iloc[0]["start_date"] == frame.loc[250, "Date"].strftime("%Y-%m-%d")
    assert rows.iloc[0]["outcome"] == "failure"
    assert "entry_candle" not in rows.columns
    assert rows.iloc[0]["entry_pullback_date"] == frame.loc[249, "Date"].strftime(
        "%Y-%m-%d"
    )
    assert rows.iloc[0]["entry_recovery_date"] == frame.loc[250, "Date"].strftime(
        "%Y-%m-%d"
    )
    assert rows.iloc[0]["entry_pullback_is_red"]
    assert rows.iloc[0]["entry_recovery_is_green"]
    assert rows.iloc[0]["entry_recovery_pullback_close"] == 100.0
    assert rows.iloc[0]["entry_recovery_recovery_close"] == 110.0
    assert rows.iloc[0]["entry_price_dslx"] == 110.0
    assert rows.iloc[0]["entry_recovery_pullback_close"] != rows.iloc[0]["start_close"]

    changed_future = frame.copy()
    changed_future.loc[251, ["Open", "Close", "High", "Low", "Volume"]] = [
        500,
        550,
        560,
        490,
        9000,
    ]
    _, original_observations = interpreter.entry_endpoints_with_observations(
        prepare_research_frame(frame), start_endpoint=250
    )
    _, future_observations = interpreter.entry_endpoints_with_observations(
        prepare_research_frame(changed_future), start_endpoint=250
    )
    assert original_observations[250] == future_observations[250]

    unconfirmed = frame.copy()
    unconfirmed.loc[250, ["Open", "Close", "High", "Low"]] = [94, 95, 96, 93]
    assert interpreter.entry_endpoints(unconfirmed, start_endpoint=249) == []


def test_dslx_named_universe_liquidity_is_checked_at_start_without_future_data():
    frame = _frame([100, 110, 120])
    frame["Open"] = frame["Close"] + 1
    frame.loc[249, "Open"] = 99
    frame["High"] = frame[["Open", "Close"]].max(axis=1) + 1
    frame["Low"] = frame[["Open", "Close"]].min(axis=1) - 1
    frame["Volume"] = 1000
    frame.loc[230:249, "Volume"] = 2000
    interpreter = DSLXInterpreter.from_program(
        "universe liquid {\n"
        "  from universe.selected\n"
        "  require liquidity { avg_turnover(20) >= 150_000 }\n"
        "}\n"
        "strategy green {\n"
        "  source universe.liquid\n"
        "  candle trigger { when => is_green }\n"
        "  entrystruct { trigger }\n"
        "  exitstruct { pass }\n"
        "}\n"
    )

    changed_future = frame.copy()
    changed_future.loc[250:, "Volume"] = 1_000_000
    weak_past = frame.copy()
    weak_past.loc[230:249, "Volume"] = 1000
    assert interpreter.entry_endpoints(frame, start_endpoint=249) == [249]
    assert interpreter.entry_endpoints(changed_future, start_endpoint=249) == [249]
    assert interpreter.entry_endpoints(weak_past, start_endpoint=249) == []


def test_success_uses_close_return_and_exports_start_day_slopes():
    frame = _frame([100, 105, 110, 111, 112])

    rows, stats = analyze_ticker_windows(
        "abc",
        frame,
        target_return_pct=10,
        max_window_days=3,
        history_years=None,
    )

    assert stats["successful_windows"] == 1
    first = rows.iloc[0]
    assert first["ticker"] == "ABC"
    assert first["start_date"] == frame.iloc[249]["Date"].strftime("%Y-%m-%d")
    assert first["target_date"] == frame.iloc[251]["Date"].strftime("%Y-%m-%d")
    assert first["profit_pct"] == 10.0
    assert first["days_to_target"] == 2
    assert first["ema_200_slope_legacy_1d"] == 0.0


def test_failed_window_restarts_from_its_lowest_close():
    frame = _frame([100, 98, 95, 106, 107, 108])

    rows, stats = analyze_ticker_windows(
        "LOW",
        frame,
        target_return_pct=10,
        max_window_days=3,
        history_years=None,
    )

    assert stats["failed_windows"] == 1
    assert stats["successful_windows"] == 1
    assert len(rows) == stats["failed_windows"] + stats["successful_windows"]
    assert rows["outcome"].tolist() == ["failure", "success"]
    success = rows.loc[rows["target_hit"] == 1].iloc[0]
    assert success["start_date"] == frame.iloc[251]["Date"].strftime("%Y-%m-%d")
    assert success["target_date"] == frame.iloc[252]["Date"].strftime("%Y-%m-%d")


def test_tied_minimum_close_uses_the_earliest_candle():
    frame = _frame([100, 95, 95, 104.5, 104.5, 104.5])

    rows, stats = analyze_ticker_windows(
        "TIE",
        frame,
        target_return_pct=10,
        max_window_days=3,
        history_years=None,
    )

    assert stats["failed_windows"] == 1
    success = rows.loc[rows["target_hit"] == 1].iloc[0]
    assert success["start_date"] == frame.iloc[250]["Date"].strftime("%Y-%m-%d")
    assert success["days_to_target"] == 2


def test_target_hit_on_exact_horizon_boundary_is_successful():
    frame = _frame([100, 101, 102, 110, 111])

    rows, stats = analyze_ticker_windows(
        "EDGE",
        frame,
        target_return_pct=10,
        max_window_days=3,
        history_years=None,
    )

    assert stats["successful_windows"] == 1
    assert rows.iloc[0]["days_to_target"] == 3


def test_incomplete_end_window_is_unresolved_and_not_exported():
    frame = _frame([100, 105, 106])

    rows, stats = analyze_ticker_windows(
        "SHORT",
        frame,
        target_return_pct=10,
        max_window_days=3,
        history_years=None,
    )

    assert rows.empty
    assert stats["unresolved_windows"] == 1
    assert stats["failed_windows"] == 0


def test_failed_windows_are_exported_with_labels_and_path_metrics():
    frame = _frame([100, 95, 102, 97])

    rows, stats = analyze_ticker_windows(
        "LABEL",
        frame,
        target_return_pct=20,
        max_window_days=3,
        history_years=None,
    )

    failure = rows.iloc[0]
    assert stats["failed_windows"] == 1
    assert failure["outcome"] == "failure"
    assert failure["target_hit"] == 0
    assert failure["target_date"] is None
    assert failure["profit_pct"] == -3.0
    assert failure["maximum_profit_pct"] == 2.0
    assert failure["maximum_drawdown_pct"] == -5.0
    assert pd.isna(failure["days_to_target"])


def test_future_prices_do_not_change_start_day_indicator_slopes():
    first = _frame([100, 101, 102, 110, 111])
    second = first.copy()
    second.loc[second.index[-3] :, "Close"] = [102, 150, 70]

    first_rows, _ = analyze_ticker_windows(
        "SAFE",
        first,
        target_return_pct=1,
        max_window_days=2,
        history_years=None,
    )
    second_rows, _ = analyze_ticker_windows(
        "SAFE",
        second,
        target_return_pct=1,
        max_window_days=2,
        history_years=None,
    )

    assert (
        first_rows.iloc[0][RESEARCH_FEATURE_COLUMNS].tolist()
        == second_rows.iloc[0][RESEARCH_FEATURE_COLUMNS].tolist()
    )


def test_price_scaling_preserves_normalized_and_regression_ema_features():
    frame = _frame([100, 101, 102, 103, 104])
    scaled = frame.copy()
    scaled["Close"] *= 17

    first = prepare_research_frame(frame).iloc[-1]
    second = prepare_research_frame(scaled).iloc[-1]
    scale_independent = [
        column
        for column in RESEARCH_FEATURE_COLUMNS
        if "legacy" not in column and not column.startswith("rsi_")
    ]

    assert first[scale_independent].tolist() == pytest.approx(
        second[scale_independent].tolist()
    )


def test_research_regression_feature_uses_shared_trend_calculation():
    frame = _frame([100, 101, 102, 103, 104])
    prepared = prepare_research_frame(frame)
    ema_20 = frame["Close"].ewm(span=20, adjust=False).mean()
    expected = log_regression_trend(ema_20.iloc[-21:])

    assert prepared.iloc[-1]["ema_20_reg_slope_pct_20"] == pytest.approx(
        expected.slope_pct
    )
    assert prepared.iloc[-1]["ema_20_reg_r_squared_20"] == pytest.approx(
        expected.r_squared
    )


def test_pattern_analysis_reconciles_counts_and_excludes_missing_values():
    frame = pd.DataFrame(
        {
            "target_hit": [1, 0, 1, 0, 1, 0],
            "ema_20_slope_pct_10": [1.0, 2.0, 3.0, 4.0, float("nan"), 6.0],
            "ema_50_slope_pct_20": [1.0, 1.0, 2.0, 2.0, 3.0, float("inf")],
        }
    )

    result = build_research_pattern_analysis(
        frame,
        feature="ema_20_slope_pct_10",
        x_feature="ema_20_slope_pct_10",
        y_feature="ema_50_slope_pct_20",
        bins=4,
        minimum_cell_count=2,
    )

    assert result["overall"]["labeled_count"] == 6
    assert result["overall"]["hit_rate_pct"] == 50.0
    assert result["single"]["usable_count"] == 5
    assert result["single"]["excluded_count"] == 1
    assert result["single"]["success_count"] == 2
    assert result["single"]["failure_count"] == 3
    assert sum(item["count"] for item in result["single"]["quantile_bins"]) == 5
    assert result["heatmap"]["usable_count"] == 4
    assert sum(cell["count"] for cell in result["heatmap"]["cells"]) == 4
    assert any(
        cell["count"] == 1 and cell["hit_rate_pct"] is None
        for cell in result["heatmap"]["cells"]
    )


def test_pattern_analysis_handles_flat_duplicate_features():
    frame = pd.DataFrame(
        {
            "target_hit": [1, 0, 1, 0],
            "ema_20_slope_pct_10": [0.5, 0.5, 0.5, 0.5],
            "ema_50_slope_pct_20": [1.0, 1.0, 1.0, 1.0],
        }
    )

    result = build_research_pattern_analysis(
        frame,
        feature="ema_20_slope_pct_10",
        x_feature="ema_20_slope_pct_10",
        y_feature="ema_50_slope_pct_20",
        bins=10,
        minimum_cell_count=4,
    )

    assert len(result["single"]["quantile_bins"]) == 1
    assert result["single"]["quantile_bins"][0]["count"] == 4
    assert len(result["heatmap"]["cells"]) == 1
    assert result["heatmap"]["cells"][0]["hit_rate_pct"] == 50.0


def test_pattern_analysis_rejects_unknown_features_and_invalid_controls():
    frame = pd.DataFrame(
        {
            "target_hit": [1],
            "ema_20_slope_pct_10": [1.0],
            "ema_50_slope_pct_20": [1.0],
        }
    )
    arguments = {
        "feature": "ema_20_slope_pct_10",
        "x_feature": "ema_20_slope_pct_10",
        "y_feature": "ema_50_slope_pct_20",
    }

    with pytest.raises(ValueError, match="Unknown research feature"):
        build_research_pattern_analysis(frame, **{**arguments, "feature": "close"})
    with pytest.raises(ValueError, match="between 4 and 20"):
        build_research_pattern_analysis(frame, **arguments, bins=3)
    with pytest.raises(ValueError, match="positive"):
        build_research_pattern_analysis(frame, **arguments, minimum_cell_count=0)


def test_research_rates_keep_hit_rate_and_success_failure_quotient_distinct():
    rates = calculate_research_rates(40, 60)

    assert rates["windows_completed"] == 100
    assert rates["hit_rate_pct"] == 40.0
    assert rates["success_failure_quotient_pct"] == 66.67
    assert rates["success_failure_quotient_state"] == "finite"


def test_research_rates_handle_zero_failures_and_no_resolved_windows():
    no_failures = calculate_research_rates(4, 0)
    empty = calculate_research_rates(0, 0)

    assert no_failures["hit_rate_pct"] == 100.0
    assert no_failures["success_failure_quotient_pct"] is None
    assert no_failures["success_failure_quotient_state"] == "no_failures"
    assert empty["hit_rate_pct"] is None
    assert empty["success_failure_quotient_state"] == "no_resolved_windows"


def test_prepared_frame_cache_reuses_copies_and_invalidates_old_revision():
    cache = PreparedFrameCache(max_entries=2)
    original = pd.DataFrame({"close": [100.0]})
    cache.put("abc", "2026-01-01", original)

    cached = cache.get("ABC", "2026-01-01")
    assert cached is not None
    cached.loc[0, "close"] = 1.0
    assert cache.get("ABC", "2026-01-01").loc[0, "close"] == 100.0

    cache.put("ABC", "2026-01-02", pd.DataFrame({"close": [101.0]}))
    assert cache.get("ABC", "2026-01-01") is None
    assert cache.get("ABC", "2026-01-02").loc[0, "close"] == 101.0


def test_prepared_frame_cache_evicts_least_recently_used_entry():
    cache = PreparedFrameCache(max_entries=2)
    frame = pd.DataFrame({"close": [100.0]})
    cache.put("AAA", "1", frame)
    cache.put("BBB", "1", frame)
    assert cache.get("AAA", "1") is not None

    cache.put("CCC", "1", frame)

    assert len(cache) == 2
    assert cache.get("AAA", "1") is not None
    assert cache.get("BBB", "1") is None
    assert cache.get("CCC", "1") is not None


def test_window_progress_reports_authoritative_success_and_failure_counts():
    snapshots = []
    frame = _frame([100, 98, 95, 106, 107, 108])

    _, stats = analyze_ticker_windows(
        "LIVE",
        frame,
        target_return_pct=10,
        max_window_days=3,
        history_years=None,
        window_progress_callback=snapshots.append,
    )

    assert snapshots[0]["failed_windows"] == 1
    assert snapshots[-1]["successful_windows"] == 1
    assert snapshots[-1] == stats
