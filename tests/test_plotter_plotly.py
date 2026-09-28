import base64
import json
import numpy as np
import pandas as pd

from ETF_screener.plotter_plotly import InteractivePlotter
from ETF_screener.indicators import add_indicators, calculate_stoch_rsi


def _trace_y(trace_dict):
    y = trace_dict.get("y")
    if isinstance(y, dict) and "bdata" in y:
        return np.frombuffer(base64.b64decode(y["bdata"]), dtype=y.get("dtype", "f8"))
    return np.asarray(y, dtype=float)


def test_dslx_source_aware_ema_calls_are_extracted_for_chart_overlays():
    plotter = InteractivePlotter()

    specs = plotter._extract_ema_specs(
        'candle.ema("low", 20, "high", 20).body_within '
        '&& candle.ema("close", 50) > 0 && candle.ema(200) > 0'
    )

    assert specs == [
        (20, "low"),
        (20, "high"),
        (50, "close"),
        (200, "close"),
    ]


def test_dslx_stoch_rsi_chart_uses_displayed_heikin_ashi_close():
    count = 80
    close = 100.0 + np.sin(np.arange(count) / 3.0) * 4.0 + np.arange(count) * 0.05
    df = pd.DataFrame(
        {
            "Date": pd.date_range(start="2024-01-01", periods=count),
            "Open": close - 0.2,
            "High": close + 0.8,
            "Low": close - 0.7,
            "Close": close,
            "Volume": np.full(count, 10_000.0),
        }
    )
    plotter = InteractivePlotter()
    _ha_open, _ha_high, _ha_low, ha_close = plotter._heikin_ashi_ohlc(df)
    expected_k, expected_d = calculate_stoch_rsi(ha_close)

    figure = plotter.create_plot(
        df,
        "TEST",
        strategy_content="candle turn { when => stoch_rsi(14).k > stoch_rsi(14).d }",
    )
    traces = {
        str(trace.name): _trace_y(trace.to_plotly_json())
        for trace in figure.data
        if str(getattr(trace, "name", "")) in {"StochRSI K", "StochRSI D"}
    }

    assert np.allclose(traces["StochRSI K"], expected_k, equal_nan=True)
    assert np.allclose(traces["StochRSI D"], expected_d, equal_nan=True)


def test_high_low_ema_ribbon_uses_heikin_ashi_wicks():
    df = pd.DataFrame(
        {
            "Date": pd.date_range(start="2024-01-01", periods=4),
            "Open": [0.40, 0.45, 1.00, 1.10],
            "High": [0.50, 0.55, 1.20, 1.30],
            "Low": [0.30, 0.35, 0.90, 1.00],
            "Close": [0.45, 0.40, 1.10, 1.20],
            "Volume": [1000.0] * 4,
        }
    )
    plotter = InteractivePlotter()
    fig = plotter.create_plot(
        df,
        "TEST",
        indicator_params={
            "candle_mode": "heikin_ashi",
            "ema_overlay_periods": [2],
            "ema_overlay_specs": [
                {"period": 2, "source": "high"},
                {"period": 2, "source": "low"},
            ],
        },
    )
    traces = {trace.name: trace for trace in fig.data}
    _, ha_high, ha_low, _ = plotter._heikin_ashi_ohlc(df)
    assert np.allclose(
        _trace_y({"y": traces["EMA 2 High"].y}),
        ha_high.ewm(span=2, adjust=False).mean(),
    )
    assert np.allclose(
        _trace_y({"y": traces["EMA 2 Low"].y}),
        ha_low.ewm(span=2, adjust=False).mean(),
    )
    assert traces["EMA 2 Low"].fill == "tonexty"


def test_context_ribbon_preserves_false_gaps():
    dates = pd.date_range(start="2024-01-01", periods=6)
    close = np.array([101.0, 99.0, 102.0, 98.0, 103.0, 97.0])
    ema_200 = np.array([100.0] * 6)
    ema_200_slope = np.array([1.0] * 6)

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.array([1000.0] * 6),
            "ema_200": ema_200,
            "ema_200_slope": ema_200_slope,
        }
    )

    strategy_content = """
BEGIN CONTEXT_REGIME
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END
"""

    plotter = InteractivePlotter()
    fig = plotter.create_plot(df, "TEST", strategy_content=strategy_content)

    # Block name "CONTEXT_REGIME" is rendered as a readable display label.
    context_traces = [
        t for t in fig.data if getattr(t, "name", "") == "Context Regime - #2563eb"
    ]
    assert context_traces, "Expected context ribbon trace to be present"

    trace = context_traces[0]
    assert trace.type == "bar"

    # Validate the evaluated mask preserves false positions.
    ribbon = plotter._build_strategy_layer_ribbons(strategy_content)[0]
    clean = plotter._to_eval_condition(ribbon["condition"])
    eval_df = df.copy()
    eval_df.columns = [c.lower() for c in eval_df.columns]
    eval_df = plotter._prepare_eval_columns(eval_df, clean)
    mask = eval_df.eval(clean, engine="python").fillna(False).astype(bool)
    false_positions = np.flatnonzero(~mask.to_numpy()).tolist()
    assert false_positions == [1, 3, 5]


def test_context_ribbon_has_left_side_label_annotation():
    dates = pd.date_range(start="2024-01-01", periods=4)
    close = np.array([101.0, 99.0, 102.0, 98.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.array([1000.0] * 4),
            "ema_200": np.array([100.0] * 4),
            "ema_200_slope": np.array([1.0] * 4),
        }
    )

    strategy_content = """
BEGIN CONTEXT_REGIME
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )

    # Block "CONTEXT_REGIME" → readable left gutter label with condition summary
    labels = [
        a for a in fig.layout.annotations if "Context Regime" in getattr(a, "text", "")
    ]
    assert labels, "Expected left-side annotation for Context_Regime"

    label = labels[0]
    assert label.xref == "paper"
    assert label.yref == "paper"
    assert label.xanchor == "left"
    assert label.align == "left"
    assert label.font.size == 10
    assert fig.layout.margin.l == 160
    assert float(label.x) == float(fig.layout.legend.x)
    assert fig.layout.legend.xanchor == "left"


def test_chart_labels_indicator_panels_in_left_gutter_and_frames_each_panel():
    dates = pd.date_range(start="2024-01-01", periods=20)
    close = np.linspace(100.0, 110.0, len(dates))
    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(len(dates), 1000.0),
            "RSI": np.linspace(35.0, 65.0, len(dates)),
            "MACD": np.linspace(-1.0, 1.0, len(dates)),
            "MACD_Signal": np.linspace(-0.5, 0.5, len(dates)),
        }
    )

    fig = InteractivePlotter(show_ribbons=False).create_plot(
        df,
        "TEST",
        strategy_content="FILTER: RSI > 50\nFILTER: MACD > MACD_Signal",
    )

    panel_labels = {
        getattr(annotation, "text", ""): annotation
        for annotation in fig.layout.annotations
        if getattr(annotation, "text", "")
        in {
            "<b>Price</b>",
            "<b>MACD</b>",
            "<b>RSI</b>",
            "<b>Volume</b>",
            "<b>Aggregated</b>",
        }
    }
    assert set(panel_labels) == {
        "<b>Price</b>",
        "<b>MACD</b>",
        "<b>RSI</b>",
        "<b>Volume</b>",
    }
    assert all(getattr(trace, "name", "") != "Aggregated" for trace in fig.data)
    assert all(annotation.xref == "paper" for annotation in panel_labels.values())
    assert all(float(annotation.x) == -0.08 for annotation in panel_labels.values())

    expected_rows = len([key for key in fig.layout if str(key).startswith("yaxis")])
    border_shapes = [shape for shape in fig.layout.shapes if shape.type == "rect"]
    assert len(border_shapes) == expected_rows
    assert all(shape.line.width == 1 for shape in border_shapes)
    assert all(shape.line.color == "#e2e8f0" for shape in border_shapes)


def test_volume_pane_uses_log_scale_without_changing_price_scale():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.linspace(100.0, 104.0, len(dates))
    frame = pd.DataFrame(
        {
            "Date": dates,
            "Open": close - 0.5,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": [5_000, 25_000, 100_000, 300_000, 6_000_000],
        }
    )

    fig = InteractivePlotter(show_ribbons=False).create_plot(frame, "LOGVOL")
    volume_trace = next(trace for trace in fig.data if trace.name == "Volume")
    axis_suffix = str(volume_trace.yaxis).removeprefix("y")
    volume_axis_name = f"yaxis{axis_suffix}" if axis_suffix else "yaxis"

    assert fig.layout[volume_axis_name].type == "log"
    assert fig.layout.yaxis.type != "log"


def test_heikin_ashi_close_ema_uses_same_series_as_dslx_strategy():
    dates = pd.date_range(start="2024-01-01", periods=6)
    frame = pd.DataFrame(
        {
            "Date": dates,
            "Open": [10.0, 10.0, 10.0, 10.0, 10.0, 15.0],
            "High": [11.0, 11.0, 11.0, 11.0, 11.0, 16.0],
            "Low": [9.0, 9.0, 9.0, 9.0, 9.0, 10.0],
            "Close": [10.0, 10.0, 10.0, 10.0, 10.0, 11.0],
            "Volume": [100_000.0] * 6,
        }
    )
    strategy = 'candle rule { when => ema("close", 3).slope > 0 }'

    figure = InteractivePlotter(show_ribbons=False).create_plot(
        frame,
        "HAEMA",
        strategy_content=strategy,
        indicator_params={"candle_mode": "heikin_ashi"},
    )
    ema_trace = next(trace for trace in figure.data if trace.name == "EMA 3 Close")
    expected_ha_close = (
        frame["Open"] + frame["High"] + frame["Low"] + frame["Close"]
    ) / 4.0
    expected = expected_ha_close.ewm(span=3, adjust=False).mean()
    raw_close_ema = frame["Close"].ewm(span=3, adjust=False).mean()

    plotted_ema = _trace_y({"y": ema_trace.y})
    assert np.allclose(plotted_ema, expected.to_numpy())
    assert not np.allclose(plotted_ema, raw_close_ema)
    assert float(plotted_ema[-1] - plotted_ema[-2]) > 0


def test_prepare_eval_columns_supports_supertrend_flat():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([100.0, 100.0, 100.0, 101.0, 101.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.array([1000.0] * 5),
            "st_10_4": np.array([99.0, 99.0, 99.0, 100.0, 100.0]),
        }
    )

    plotter = InteractivePlotter()
    eval_df = df.copy()
    eval_df.columns = [c.lower() for c in eval_df.columns]
    eval_df = plotter._prepare_eval_columns(eval_df, "st_10_4_is_flat")

    assert "st_10_4_is_flat" in eval_df.columns
    assert eval_df["st_10_4_is_flat"].tolist() == [False, True, True, False, True]


def test_prepare_eval_columns_supports_supertrend_near_flat():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([100.0, 100.0, 100.0, 100.0, 100.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.array([1000.0] * 5),
            "st_10_4": np.array([99.0, 99.05, 99.08, 99.09, 99.10]),
        }
    )

    plotter = InteractivePlotter()
    eval_df = df.copy()
    eval_df.columns = [c.lower() for c in eval_df.columns]
    eval_df = plotter._prepare_eval_columns(eval_df, "st_10_4_is_near_flat")

    assert "st_10_4_is_near_flat" in eval_df.columns
    assert eval_df["st_10_4_is_near_flat"].tolist() == [
        False,
        True,
        True,
        True,
        True,
    ]


def test_prepare_eval_columns_supports_ema_slope_flip_helpers():
    df = pd.DataFrame(
        {
            "ema_50": np.array([10.0, 11.0, 12.0, 12.0, 11.0, 10.0, 10.0, 11.0]),
        }
    )

    plotter = InteractivePlotter()
    eval_df = plotter._prepare_eval_columns(
        df.copy(), "ema_50_slope_cross_up OR ema_50_slope_cross_down"
    )

    assert "ema_50_slope" in eval_df.columns
    assert "ema_50_slope_cross_up" in eval_df.columns
    assert "ema_50_slope_cross_down" in eval_df.columns
    assert eval_df["ema_50_slope_cross_up"].tolist() == [
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        True,
    ]
    assert eval_df["ema_50_slope_cross_down"].tolist() == [
        False,
        False,
        False,
        False,
        True,
        False,
        False,
        False,
    ]


def test_create_plot_draws_anchored_vwap_overlay_when_strategy_references_it():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([10.0, 9.0, 8.0, 9.0, 10.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.array([1000.0] * 5),
            "avwap_low_3": np.array([10.0, 9.0, 8.0, 8.5, 9.0]),
        }
    )

    fig = InteractivePlotter().create_plot(
        df,
        "TEST",
        strategy_content="TRIGGER: cross_up(close, avwap_low_3)\nEXIT: close < avwap_low_3",
    )

    trace_names = {getattr(t, "name", "") for t in fig.data}
    assert "AVWAP Low 3" in trace_names


def test_create_plot_hides_sell_signal_markers():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([100.0, 102.0, 101.0, 103.0, 102.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.array([1000.0] * 5),
            "Signal": np.array([0, 1, 0, -1, 0]),
            "ema_200": np.array([99.0] * 5),
            "ema_200_slope": np.array([1.0] * 5),
        }
    )

    fig = InteractivePlotter().create_plot(df, "TEST", strategy_content=None)

    trace_names = {getattr(t, "name", "") for t in fig.data}
    assert "Sell Signal" not in trace_names
    assert "Buy Signal" not in trace_names


def test_ribbons_do_not_draw_gray_base_background_traces():
    dates = pd.date_range(start="2024-01-01", periods=4)
    close = np.array([101.0, 99.0, 102.0, 98.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.array([1000.0] * 4),
            "ema_200": np.array([100.0] * 4),
            "ema_200_slope": np.array([1.0] * 4),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )

    trace_names = {getattr(t, "name", "") for t in fig.data}
    assert "Context base" not in trace_names
    assert "Aggregated base" not in trace_names


def test_only_bottom_xaxis_shows_ticklabels_for_ribbon_layout():
    dates = pd.date_range(start="2024-01-01", periods=8)
    close = np.array([100.0, 101.0, 99.0, 102.0, 98.0, 103.0, 97.0, 104.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.array([1000.0] * 8),
            "ema_200": np.array([99.0] * 8),
            "ema_200_slope": np.array([1.0] * 8),
            "ema_50": np.array([99.5] * 8),
            "macd": np.array([0.1] * 8),
            "macd_signal": np.array([0.0] * 8),
            "macd_d1": np.array([0.05] * 8),
            "macd_signal_d1": np.array([0.01] * 8),
            "macd_hist_d1": np.array([-0.1] * 8),
            "vol_ema_20": np.array([900.0] * 8),
        }
    )

    strategy_content = """
BEGIN CONTEXT_REGIME
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END

BEGIN SETUP_COMPRESSION
FILTER: close > ema_50
END

BEGIN TRIGGER_MACD_CROSS
TRIGGER: macd > macd_signal AND macd_d1 <= macd_signal_d1
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )

    xaxis_keys = [k for k in fig.layout if str(k).startswith("xaxis")]
    assert xaxis_keys, "Expected at least one xaxis in layout"

    bottom_label_axes = [
        k for k in xaxis_keys if getattr(fig.layout[k], "showticklabels", False)
    ]
    assert len(bottom_label_axes) == 1
    bottom_axis = bottom_label_axes[0]

    for k in xaxis_keys:
        is_bottom = k == bottom_axis
        ticks = getattr(fig.layout[k], "ticks", None)
        showline = getattr(fig.layout[k], "showline", None)
        assert (ticks == "outside") == is_bottom
        assert bool(showline) == is_bottom


def test_xaxes_hide_weekends_and_missing_weekday_trading_days():
    dates = pd.to_datetime(["2024-01-04", "2024-01-05", "2024-01-08", "2024-01-10"])
    close = np.array([100.0, 101.0, 102.0, 103.0])
    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": [1000.0] * len(close),
        }
    )

    fig = InteractivePlotter().create_plot(df, "TEST")
    xaxis = fig.layout.xaxis
    rangebreaks = [item.to_plotly_json() for item in xaxis.rangebreaks]

    assert {"bounds": ["sat", "mon"]} in rangebreaks
    assert {"values": ["2024-01-09"]} in rangebreaks


def test_heikin_ashi_is_default_and_uses_transformed_ohlc():
    df = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2024-01-04", "2024-01-05"]),
            "Open": [10.0, 20.0],
            "High": [14.0, 24.0],
            "Low": [8.0, 18.0],
            "Close": [12.0, 22.0],
            "Volume": [1000.0, 1200.0],
        }
    )

    fig = InteractivePlotter().create_plot(df, "TEST")
    candles = next(trace for trace in fig.data if trace.type == "candlestick")
    ha_open, ha_high, ha_low, ha_close = InteractivePlotter._heikin_ashi_ohlc(df)

    assert candles.name == "Heikin Ashi"
    assert ha_close.tolist() == [11.0, 21.0]
    assert ha_open.tolist() == [11.0, 11.0]
    assert ha_high.tolist() == [14.0, 24.0]
    assert ha_low.tolist() == [8.0, 11.0]


def test_volume_colors_follow_displayed_heikin_ashi_candles():
    """A raw red bar can still be a green Heikin-Ashi candle."""
    df = pd.DataFrame(
        {
            "Date": pd.date_range("2024-01-01", periods=2),
            "Open": [10.0, 20.0],
            "High": [11.0, 21.0],
            "Low": [9.0, 18.0],
            "Close": [10.0, 19.0],
            "Volume": [1_000.0, 10_000.0],
        }
    )

    fig = InteractivePlotter().create_plot(df, "TEST")
    volume = next(
        trace for trace in fig.data if trace.type == "bar" and trace.name == "Volume"
    )

    # The second raw candle is red (19 < 20), but its HA close (19.5) is
    # above its HA open (10), so its volume spike must be green too.
    assert list(volume.marker.color) == ["green", "green"]


def test_simplified_dsl_does_not_fallback_to_default_ribbons():
    dates = pd.date_range(start="2024-01-01", periods=10)
    close = np.linspace(100.0, 105.0, 10)

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(10, 200000.0),
            "ema_200": np.linspace(95.0, 100.0, 10),
            "ema_200_slope": np.full(10, 0.1),
            "macd": np.linspace(0.1, 0.3, 10),
            "macd_signal": np.linspace(0.05, 0.25, 10),
            "macd_d1": np.linspace(0.09, 0.29, 10),
            "macd_signal_d1": np.linspace(0.06, 0.26, 10),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END

BEGIN TRIGGER
TRIGGER: macd > macd_signal AND macd_d1 <= macd_signal_d1
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    label_texts = {getattr(a, "text", "") for a in fig.layout.annotations}

    assert any("Context" in text for text in label_texts)
    assert any("Trigger" in text for text in label_texts)
    assert "<b>Setup</b>" not in label_texts
    assert "<b>Risk</b>" not in label_texts


def test_trigger_ribbon_uses_markers_for_single_bar_visibility():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([100.0, 101.0, 102.0, 103.0, 104.0])

    # Build one clear MACD cross at index 1.
    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(5, 200000.0),
            "ema_200": np.full(5, 95.0),
            "ema_200_slope": np.full(5, 0.1),
            "macd": np.array([-0.2, 0.1, 0.2, 0.25, 0.3]),
            "macd_signal": np.array([-0.1, 0.0, 0.1, 0.2, 0.25]),
            "macd_d1": np.array([-0.3, -0.2, 0.1, 0.2, 0.25]),
            "macd_signal_d1": np.array([-0.2, -0.1, 0.0, 0.1, 0.2]),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END

BEGIN TRIGGER
TRIGGER: macd > macd_signal AND macd_d1 <= macd_signal_d1
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    trigger_traces = [
        t
        for t in fig.data
        if getattr(t, "name", "").startswith("Trigger")
        and getattr(t, "type", "") == "bar"
    ]

    assert trigger_traces, "Expected trigger ribbon trace"
    assert any(" - " in getattr(t, "name", "") for t in trigger_traces)


def test_context_and_trigger_ribbons_use_same_line_width():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([100.0, 101.0, 102.0, 103.0, 104.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(5, 200000.0),
            "ema_200": np.full(5, 95.0),
            "ema_200_slope": np.full(5, 0.1),
            "macd": np.array([-0.2, 0.1, 0.2, 0.25, 0.3]),
            "macd_signal": np.array([-0.1, 0.0, 0.1, 0.2, 0.25]),
            "macd_d1": np.array([-0.3, -0.2, 0.1, 0.2, 0.25]),
            "macd_signal_d1": np.array([-0.2, -0.1, 0.0, 0.1, 0.2]),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END

BEGIN TRIGGER
TRIGGER: macd > macd_signal AND macd_d1 <= macd_signal_d1
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    context_trace = next(
        t
        for t in fig.data
        if getattr(t, "name", "").startswith("Context")
        and getattr(t, "type", "") == "bar"
    )
    trigger_trace = next(
        t
        for t in fig.data
        if getattr(t, "name", "").startswith("Trigger")
        and getattr(t, "type", "") == "bar"
    )
    # Both are bar traces; active bars should have the same height (lane_span).
    assert context_trace.type == "bar"
    assert trigger_trace.type == "bar"
    assert context_trace.width == trigger_trace.width


def test_aggregated_ribbon_uses_markers_for_single_bar_visibility():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([100.0, 101.0, 102.0, 103.0, 104.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(5, 200000.0),
            "ema_200": np.full(5, 95.0),
            "ema_200_slope": np.full(5, 0.1),
            "macd": np.array([-0.2, 0.1, 0.2, 0.25, 0.3]),
            "macd_signal": np.array([-0.1, 0.0, 0.1, 0.2, 0.25]),
            "macd_d1": np.array([-0.3, -0.2, 0.1, 0.2, 0.25]),
            "macd_signal_d1": np.array([-0.2, -0.1, 0.0, 0.1, 0.2]),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END

BEGIN TRIGGER
TRIGGER: macd > macd_signal AND macd_d1 <= macd_signal_d1
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    aggregated_traces = [t for t in fig.data if getattr(t, "name", "") == "Aggregated"]

    assert aggregated_traces, "Expected aggregated ribbon trace"
    assert aggregated_traces[0].type == "bar"
    assert aggregated_traces[0].width is not None


def test_aggregated_ribbon_matches_trigger_only_when_context_is_true():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([94.0, 101.0, 94.0, 103.0, 104.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(5, 200000.0),
            "ema_200": np.full(5, 95.0),
            "ema_200_slope": np.full(5, 0.1),
            "macd": np.array([-0.2, 0.1, -0.1, 0.2, 0.3]),
            "macd_signal": np.array([-0.1, 0.0, 0.0, 0.1, 0.2]),
            "macd_d1": np.array([-0.3, -0.2, -0.2, -0.1, 0.2]),
            "macd_signal_d1": np.array([-0.2, -0.1, -0.1, 0.0, 0.1]),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END

BEGIN TRIGGER
TRIGGER: macd > macd_signal AND macd_d1 <= macd_signal_d1
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    _trigger_trace = next(
        t
        for t in fig.data
        if getattr(t, "name", "").startswith("Trigger")
        and getattr(t, "type", "") == "bar"
    )
    _aggregated_trace = next(
        t for t in fig.data if getattr(t, "name", "") == "Aggregated"
    )

    _fig_json = json.loads(fig.to_json())
    trigger_y = _trace_y(
        next(t for t in _fig_json["data"] if t.get("name", "").startswith("Trigger - "))
    )
    aggregated_y = _trace_y(
        next(t for t in _fig_json["data"] if t.get("name") == "Aggregated")
    )

    # Index 1: trigger fires, context true → both active
    # Index 2: context false → aggregated must be 0
    # Index 3: context true, trigger fires → both active
    assert trigger_y[1] > 0
    assert trigger_y[2] == 0
    assert trigger_y[3] > 0
    assert aggregated_y[1] > 0
    assert aggregated_y[2] == 0
    assert aggregated_y[3] > 0


def test_aggregate_rules_fallback_when_setup_block_missing():
    dates = pd.date_range(start="2024-01-01", periods=5)
    close = np.array([94.0, 101.0, 94.0, 103.0, 104.0])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(5, 200000.0),
            "ema_200": np.full(5, 95.0),
            "ema_200_slope": np.full(5, 0.1),
            "macd": np.array([-0.2, 0.1, -0.1, 0.2, 0.3]),
            "macd_signal": np.array([-0.1, 0.0, 0.0, 0.1, 0.2]),
            "macd_d1": np.array([-0.3, -0.2, -0.2, -0.1, 0.2]),
            "macd_signal_d1": np.array([-0.2, -0.1, -0.1, 0.0, 0.1]),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END

BEGIN TRIGGER
TRIGGER: macd > macd_signal AND macd_d1 <= macd_signal_d1
END
"""

    plotter = InteractivePlotter()
    plotter.ribbon_config["aggregate"] = {
        "rules": [
            {
                "when": "IsContext and IsSetup and IsTrigger",
                "aggregate": "context and setup and trigger",
            },
            {
                "when": "IsContext and IsSetup",
                "aggregate": "context and setup",
            },
            {
                "when": "IsContext and IsTrigger",
                "aggregate": "context and trigger",
            },
        ],
        "fill_condition": "context and trigger",
    }

    fig = plotter.create_plot(df, "TEST", strategy_content=strategy_content)
    _fig_json = json.loads(fig.to_json())

    aggregated_y = _trace_y(
        next(t for t in _fig_json["data"] if t.get("name") == "Aggregated")
    )

    # With no setup block present, rules must fall back to context AND trigger.
    assert aggregated_y[1] > 0
    assert aggregated_y[2] == 0
    assert aggregated_y[3] > 0


def test_qualify_block_merges_into_setup_lane_and_tightens_aggregate():
    dates = pd.date_range(start="2024-01-01", periods=5)
    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": np.ones(5),
            "High": np.full(5, 2.0),
            "Low": np.zeros(5),
            "Close": np.ones(5),
            "Volume": np.full(5, 200000.0),
            "ctx": np.ones(5),
            "setup_ok": np.array([0, 1, 1, 0, 1], dtype=float),
            "qual_ok": np.array([1, 0, 1, 1, 1], dtype=float),
            "trigger_ok": np.array([0, 1, 1, 1, 0], dtype=float),
            "risk_ok": np.zeros(5),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: ctx > 0.5
END

BEGIN SETUP
FILTER: setup_ok > 0.5
END

BEGIN QUALIFY
FILTER: qual_ok > 0.5
END

BEGIN TRIGGER
TRIGGER: trigger_ok > 0.5
END

BEGIN EXIT
EXIT: risk_ok > 0.5
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    fig_json = json.loads(fig.to_json())
    trace_names = [t.get("name", "") for t in fig_json["data"]]
    label_texts = {a.get("text", "") for a in fig_json["layout"].get("annotations", [])}

    assert not any(name.startswith("Qualify") for name in trace_names)
    assert "<b>Qualify</b>" not in label_texts

    setup_y = _trace_y(
        next(t for t in fig_json["data"] if t.get("name", "").startswith("Setup - "))
    )
    aggregated_y = _trace_y(
        next(t for t in fig_json["data"] if t.get("name") == "Aggregated")
    )

    # Setup lane now reflects Setup AND Qualify together: only indices 2 and 4 survive.
    assert setup_y[1] == 0
    assert setup_y[2] > 0
    assert setup_y[3] == 0
    assert setup_y[4] > 0

    # Aggregate requires Context AND merged Setup AND Trigger, so only index 2 is active.
    assert aggregated_y[1] == 0
    assert aggregated_y[2] > 0
    assert aggregated_y[3] == 0
    assert aggregated_y[4] == 0


def test_exit_ribbon_only_draws_when_ready_stack_is_vetoed():
    dates = pd.date_range(start="2024-01-01", periods=5)
    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": np.ones(5),
            "High": np.full(5, 2.0),
            "Low": np.zeros(5),
            "Close": np.ones(5),
            "Volume": np.full(5, 200000.0),
            "ctx": np.ones(5),
            "setup_ok": np.array([0, 1, 1, 0, 1], dtype=float),
            "qual_ok": np.array([1, 0, 1, 1, 1], dtype=float),
            "trigger_ok": np.array([0, 1, 1, 1, 0], dtype=float),
            "risk_ok": np.array([1, 1, 1, 0, 0], dtype=float),
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: ctx > 0.5
END

BEGIN SETUP
FILTER: setup_ok > 0.5
END

BEGIN QUALIFY
FILTER: qual_ok > 0.5
END

BEGIN TRIGGER
TRIGGER: trigger_ok > 0.5
END

BEGIN EXIT
EXIT: risk_ok > 0.5
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    fig_json = json.loads(fig.to_json())

    exit_y = _trace_y(
        next(t for t in fig_json["data"] if t.get("name", "").startswith("Exit - "))
    )
    aggregated_y = _trace_y(
        next(t for t in fig_json["data"] if t.get("name") == "Aggregated")
    )

    # Risk is true on indices 0, 1, 2, but only index 2 has Context + Setup + Trigger lined up.
    assert exit_y[0] == 0
    assert exit_y[1] == 0
    assert exit_y[2] > 0
    assert exit_y[3] == 0
    assert exit_y[4] == 0

    # The veto removes the only would-be aggregate bar.
    assert np.all(aggregated_y == 0)


def test_supertrend_overlay_is_solid_and_switches_regime_colors():
    dates = pd.date_range(start="2024-01-01", periods=8)
    close = np.array([101.0, 102.0, 103.0, 99.0, 98.0, 99.5, 101.5, 102.0])
    st = np.array([100.0, 100.5, 101.0, 101.2, 100.8, 100.2, 100.0, 100.1])
    is_green = np.array([1, 1, 1, 0, 0, 0, 1, 1], dtype=float)

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(8, 200000.0),
            "ST_Lower": np.where(is_green == 1, st, np.nan),
            "ST_Upper": np.where(is_green == 0, st, np.nan),
        }
    )

    strategy_content = """
BEGIN TRIGGER
TRIGGER: cross_down(st_10_4_is_green, 0.5)
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    st_traces = [t for t in fig.data if getattr(t, "name", "") == "Supertrend"]

    assert st_traces, "Expected Supertrend trace(s)"
    # Every segment must be a line trace.
    for tr in st_traces:
        assert getattr(tr, "mode", "") == "lines"

    # Both green (#16a34a) and red (#dc2626) segments must be present.
    line_colors = {tr.line.color for tr in st_traces}
    assert "#16a34a" in line_colors, "Expected green Supertrend segment"
    assert "#dc2626" in line_colors, "Expected red Supertrend segment"


def test_prepare_eval_columns_st_green_uses_supertrend_line():
    df = pd.DataFrame(
        {
            "close": np.array([100.0, 99.0, 101.0, 98.0]),
            "supertrend": np.array([99.0, 100.0, 100.5, 99.5]),
            # Include st_lower to ensure supertrend is preferred over lower-band fallback.
            "st_lower": np.array([97.0, 97.0, 97.0, 97.0]),
        }
    )

    out = InteractivePlotter()._prepare_eval_columns(df.copy(), "st_10_4_is_green")
    actual = out["st_10_4_is_green"].to_numpy()
    expected = np.array([1.0, 0.0, 1.0, 0.0])

    assert np.array_equal(actual, expected)


def test_prepare_eval_columns_st_red_uses_supertrend_line():
    df = pd.DataFrame(
        {
            "close": np.array([100.0, 99.0, 101.0, 98.0]),
            "supertrend": np.array([99.0, 100.0, 100.5, 99.5]),
            # Include st_lower to ensure supertrend is preferred over lower-band fallback.
            "st_lower": np.array([97.0, 97.0, 97.0, 97.0]),
        }
    )

    out = InteractivePlotter()._prepare_eval_columns(df.copy(), "st_10_4_is_red")
    actual = out["st_10_4_is_red"].to_numpy()
    expected = np.array([0.0, 1.0, 0.0, 1.0])

    assert np.array_equal(actual, expected)


def test_context_and_exit_ribbons_render_with_is_red_history():
    dates = pd.date_range(start="2024-01-01", periods=4)
    close = np.array([100.0, 99.0, 101.0, 102.0])
    st = np.array([101.0, 100.0, 100.0, 99.5])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(4, 200000.0),
            "ema_200": np.full(4, 90.0),
            "ema_200_slope": np.full(4, 1.0),
            "ema_50": np.array([120.0, 120.0, 120.0, 120.0]),
            "st_10_4": st,
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
FILTER: was_true(st_10_4_is_red, 1)
END

BEGIN TRIGGER
TRIGGER: st_10_4_is_green
END

BEGIN EXIT
EXIT: close < ema_50
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    trace_names = [getattr(t, "name", "") for t in fig.data]

    context_traces = [
        name for name in trace_names if str(name).startswith("Context - ")
    ]
    exit_traces = [name for name in trace_names if str(name).startswith("Exit - ")]

    assert context_traces, "Expected context ribbon trace"
    assert exit_traces, "Expected exit ribbon trace"


def test_supertrend_overlay_ignores_stale_green_flag_and_uses_line_relation():
    dates = pd.date_range(start="2024-01-01", periods=6)
    close = np.array([101.0, 102.0, 99.0, 98.0, 101.0, 102.0])
    st = np.array([100.0, 100.5, 100.8, 100.7, 100.4, 100.2])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(6, 100000.0),
            # Use ST_Lower/ST_Upper columns that the overlay code actually reads.
            # Rows 0-1,4-5: close > st → support. Rows 2-3: close < st → resistance.
            "ST_Lower": np.where(close > st, st, np.nan),
            "ST_Upper": np.where(close <= st, st, np.nan),
        }
    )

    strategy_content = """
BEGIN TRIGGER
TRIGGER: cross_down(st_10_4_is_green, 0.5)
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    st_traces = [t for t in fig.data if getattr(t, "name", "") == "Supertrend"]

    assert st_traces
    # Both green and red segments must be present (data has regime changes at rows 2 and 4).
    line_colors = {tr.line.color for tr in st_traces}
    assert "#16a34a" in line_colors, "Expected green Supertrend segment"
    assert "#dc2626" in line_colors, "Expected red Supertrend segment"


def test_supertrend_overlay_falls_back_to_combined_supertrend_series():
    dates = pd.date_range(start="2024-01-01", periods=8)
    close = np.array([101.0, 102.0, 103.0, 99.0, 98.0, 99.5, 101.5, 102.0])
    st = np.array([100.0, 100.5, 101.0, 101.2, 100.8, 100.2, 100.0, 100.1])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(8, 200000.0),
            "Supertrend": st,
        }
    )

    strategy_content = """
BEGIN TRIGGER
TRIGGER: cross_up(close, supertrend_10_4)
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    st_traces = [t for t in fig.data if getattr(t, "name", "") == "Supertrend"]

    assert st_traces, "Expected Supertrend trace(s) from combined series"
    for tr in st_traces:
        assert getattr(tr, "mode", "") == "lines"

    line_colors = {tr.line.color for tr in st_traces}
    assert "#16a34a" in line_colors, "Expected green Supertrend segment"
    assert "#dc2626" in line_colors, "Expected red Supertrend segment"


def test_context_ribbon_with_was_true_has_rendered_gaps():
    dates = pd.date_range(start="2024-01-01", periods=7)
    close = np.array([101.0, 102.0, 99.0, 98.0, 101.0, 99.0, 98.0])
    st = np.array([100.0, 100.2, 100.4, 100.6, 100.8, 101.0, 101.2])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(7, 100000.0),
            "st_10_4": st,
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: was_true(st_10_4_is_green, 2)
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    context_traces = [
        t
        for t in fig.data
        if getattr(t, "name", "").startswith("Context")
        and getattr(t, "type", "") == "bar"
    ]

    assert context_traces, "Expected context ribbon trace"

    # Validate the evaluated mask includes both true and false bars.
    ribbon = InteractivePlotter()._build_strategy_layer_ribbons(strategy_content)[0]
    clean = InteractivePlotter()._to_eval_condition(ribbon["condition"])
    eval_df = df.copy()
    eval_df.columns = [c.lower() for c in eval_df.columns]
    eval_df = InteractivePlotter()._prepare_eval_columns(eval_df, clean)
    mask = eval_df.eval(clean, engine="python").fillna(False).astype(bool)

    assert mask.any(), "Expected context condition to be true on some bars"
    assert (~mask).any(), "Expected context condition to be false on some bars"


def test_context_ribbon_current_green_and_was_true_renders():
    dates = pd.date_range(start="2024-01-01", periods=8)
    close = np.array([101.0, 102.0, 103.0, 99.0, 98.0, 101.0, 102.0, 97.0])
    st = np.array([100.0, 100.4, 100.8, 101.0, 100.9, 100.7, 100.6, 100.8])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(8, 100000.0),
            "st_10_4": st,
        }
    )

    strategy_content = """
BEGIN CONTEXT
FILTER: st_10_4_is_green AND was_true(st_10_4_is_green, 2)
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    context_traces = [
        t
        for t in fig.data
        if getattr(t, "name", "").startswith("Context")
        and getattr(t, "type", "") == "bar"
    ]

    assert context_traces, "Expected context ribbon trace"


def test_supertrend_overlay_stays_visible_when_strategy_has_no_supertrend():
    """Supertrend curves should stay visible on the price panel when chart data
    includes them, even if the DSL strategy is EMA-only."""
    dates = pd.date_range(start="2024-01-01", periods=6)
    close = np.array([101.0, 102.0, 99.0, 98.0, 101.0, 102.0])
    st = np.array([100.0, 100.5, 100.8, 100.7, 100.4, 100.2])

    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(6, 100000.0),
            "ema_200": np.full(6, 95.0),
            "ema_200_slope": np.full(6, 0.1),
            # Supertrend columns are present in the DataFrame …
            "ST_Lower": np.where(close > st, st, np.nan),
            "ST_Upper": np.where(close <= st, st, np.nan),
        }
    )

    # … but the strategy only uses EMA indicators.
    strategy_content = """
BEGIN CONTEXT
FILTER: close > ema_200
FILTER: ema_200_slope > 0
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )
    st_traces = [t for t in fig.data if getattr(t, "name", "") == "Supertrend"]

    assert (
        st_traces
    ), "Supertrend overlay should remain visible when chart data includes it, even if the strategy is EMA-only"


def test_strategy_curves_include_referenced_ta_panels():
    dates = pd.date_range(start="2024-01-01", periods=80)
    close = np.linspace(100.0, 130.0, len(dates))
    df = pd.DataFrame(
        {
            "Date": dates,
            "Open": close,
            "High": close + 1.0,
            "Low": close - 1.0,
            "Close": close,
            "Volume": np.full(len(dates), 100000.0),
        }
    )
    df = add_indicators(df)

    strategy_content = """
BEGIN CONTEXT
FILTER: RSI > 50
FILTER: MACD > MACD_Signal
FILTER: TSI > TSI_Signal
FILTER: EMA_50 > Close
END
"""

    fig = InteractivePlotter().create_plot(
        df, "TEST", strategy_content=strategy_content
    )

    trace_names = {str(getattr(trace, "name", "")) for trace in fig.data}
    assert "RSI" in trace_names
    assert "MACD" in trace_names
    assert "MACD Signal" in trace_names
    assert "TSI" in trace_names
    assert "TSI Signal" in trace_names
    assert any(name.startswith("EMA 50") for name in trace_names)
