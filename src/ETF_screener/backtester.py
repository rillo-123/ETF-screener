"""Backtesting engine for trading strategies."""

import hashlib
import logging
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from ETF_screener.cache_policy import cache_is_fresh, trim_cache
from ETF_screener.config_loader import get_paths
from ETF_screener.database import MarketDatabase
from ETF_screener.dslx import backtest_signals
from ETF_screener.indicators import (
    calculate_adx,
    calculate_anchored_vwap,
    calculate_ema,
    calculate_linreg_slope,
    calculate_macd,
    calculate_rsi,
    calculate_rsi_ema,
    calculate_stochastic,
    calculate_stoch_rsi,
    calculate_supertrend,
    calculate_tsi,
)
from ETF_screener.strategy_manager import CachedStrategyManager

logger = logging.getLogger(__name__)


def profit_target_outcomes(
    frame: pd.DataFrame,
    *,
    target_return_pct: float,
    horizon_days: int,
    entry_price_multiplier: float = 1.0,
) -> dict[str, object]:
    """Score every signal as an independent next-open fixed-horizon record.

    Each strategy signal starts its own observation window, including when a
    previous window for the same ticker remains active. Entry is at the next
    trading session's open, including the supplied slippage multiplier. That
    session is day one. A complete window that misses the target is a failure;
    a signal without enough future sessions is unresolved.
    """
    if target_return_pct <= 0:
        raise ValueError("target_return_pct must be positive")
    if horizon_days < 1:
        raise ValueError("horizon_days must be at least one trading day")

    columns = {str(column).lower(): str(column) for column in frame.columns}
    close_column = columns.get("close")
    open_column = columns.get("open", close_column)
    high_column = columns.get("high", close_column)
    signal_column = columns.get("target_entry_signal") or columns.get("signal")
    empty_result: dict[str, object] = {
        "target_signal_count": 0,
        "target_entries": 0,
        "target_hits": 0,
        "target_hit_rate_pct": 0.0,
        "target_speed_score_pct": 0.0,
        "target_median_days": 0.0,
        "target_days_to_hit": 0,
        "target_exit_return_pct": 0.0,
        "target_unresolved_entries": 0,
        "target_hit_days": [],
        "target_exit_returns_pct": [],
    }
    if not close_column or not open_column or not high_column or not signal_column:
        return empty_result

    close = pd.to_numeric(frame[close_column], errors="coerce").to_numpy(dtype=float)
    opens = pd.to_numeric(frame[open_column], errors="coerce").to_numpy(dtype=float)
    high = pd.to_numeric(frame[high_column], errors="coerce").to_numpy(dtype=float)
    signals = pd.to_numeric(frame[signal_column], errors="coerce").fillna(0).to_numpy()
    all_signal_indexes = np.flatnonzero(signals == 1)
    if not len(all_signal_indexes):
        return {
            **empty_result,
            "target_signal_count": 0,
        }

    hit_days: list[int] = []
    speed_scores: list[float] = []
    exit_returns: list[float] = []
    unresolved = 0
    for signal_index in all_signal_indexes:
        entry_index = int(signal_index) + 1
        window_end = entry_index + horizon_days
        if window_end > len(frame):
            unresolved += 1
            continue

        raw_entry_price = opens[entry_index]
        if not np.isfinite(raw_entry_price) or raw_entry_price <= 0:
            raw_entry_price = close[entry_index]
        if not np.isfinite(raw_entry_price) or raw_entry_price <= 0:
            unresolved += 1
            continue

        entry_price = raw_entry_price * entry_price_multiplier
        target_price = entry_price * (1 + target_return_pct / 100.0)
        forward_highs = high[entry_index:window_end]
        reached = np.flatnonzero(forward_highs >= target_price)
        if len(reached):
            days_to_target = int(reached[0]) + 1
            hit_days.append(days_to_target)
            speed_scores.append(
                ((horizon_days - days_to_target + 1) / horizon_days) * 100.0
            )
            exit_returns.append(float(target_return_pct))
            continue

        speed_scores.append(0.0)
        horizon_close = close[window_end - 1]
        if not np.isfinite(horizon_close) or horizon_close <= 0:
            horizon_close = entry_price
        exit_returns.append(((horizon_close / entry_price) - 1.0) * 100.0)

    eligible_count = len(exit_returns)
    hit_count = len(hit_days)
    median_days = float(np.median(hit_days)) if hit_days else 0.0
    return {
        "target_signal_count": int(len(all_signal_indexes)),
        "target_entries": eligible_count,
        "target_hits": hit_count,
        "target_hit_rate_pct": (
            round(hit_count * 100.0 / eligible_count, 2) if eligible_count else 0.0
        ),
        "target_speed_score_pct": (
            round(float(np.mean(speed_scores)), 2) if speed_scores else 0.0
        ),
        "target_median_days": round(median_days, 2),
        "target_days_to_hit": round(median_days, 2),
        "target_exit_return_pct": (
            round(float(np.mean(exit_returns)), 2) if exit_returns else 0.0
        ),
        "target_unresolved_entries": unresolved,
        "target_hit_days": hit_days,
        "target_exit_returns_pct": [round(value, 4) for value in exit_returns],
    }


def _heikin_ashi_ohlc(frame: pd.DataFrame) -> dict[str, pd.Series]:
    """Build the Heikin-Ashi OHLC series used by the readable DSL aliases."""
    raw_close = pd.to_numeric(frame["close"], errors="coerce")
    raw_open = pd.to_numeric(frame.get("open", raw_close), errors="coerce")
    raw_high = pd.to_numeric(frame.get("high", raw_close), errors="coerce")
    raw_low = pd.to_numeric(frame.get("low", raw_close), errors="coerce")
    ha_close = (raw_open + raw_high + raw_low + raw_close) / 4.0
    ha_open = ((raw_open + raw_close) / 2.0).copy()
    for index in range(1, len(ha_open)):
        ha_open.iloc[index] = (ha_open.iloc[index - 1] + ha_close.iloc[index - 1]) / 2.0
    return {
        "ha_open": ha_open,
        "ha_high": pd.concat([raw_high, ha_open, ha_close], axis=1).max(axis=1),
        "ha_low": pd.concat([raw_low, ha_open, ha_close], axis=1).min(axis=1),
        "ha_close": ha_close,
    }


def _worker_run_remote(
    ticker,
    db_path,
    initial_capital,
    commission,
    slippage_pct,
    base_strategy,
    days,
    indicators_setup,
    kwargs,
):
    bt = Backtester(
        db_path=db_path,
        initial_capital=initial_capital,
        commission=commission,
        slippage_pct=slippage_pct,
    )
    return bt.run_strategy(
        ticker=ticker,
        strategy_func=base_strategy,
        days=days,
        indicators_setup=indicators_setup,
        strategy_kwargs=kwargs,
    )


def _worker_run_remote_scripted(
    ticker,
    db_path,
    initial_capital,
    commission,
    slippage_pct,
    days,
    indicators_setup,
    kwargs,
):
    """Process-safe worker for the common scripted-strategy path."""
    bt = Backtester(
        db_path=db_path,
        initial_capital=initial_capital,
        commission=commission,
        slippage_pct=slippage_pct,
    )
    return bt.run_strategy(
        ticker=ticker,
        strategy_func=bt.scripted_strategy,
        days=days,
        indicators_setup=indicators_setup,
        strategy_kwargs=kwargs,
    )


class Backtester:
    RESULT_CACHE_VERSION = "backtest_result_v7"

    def __init__(
        self,
        db_path=None,
        initial_capital=10000.0,
        commission=5.0,
        slippage_pct=0.1,
    ):
        if db_path is None:
            self.db_path = get_paths()["data"]["etf_db"]
        else:
            self.db_path = db_path
        # self.db = MarketDatabase(db_path) # Removed to allow pickling for multiprocessing
        self.initial_capital = initial_capital
        self.commission = commission
        self.slippage_pct = slippage_pct

    @property
    def db(self):
        """Lazy loader for database to avoid pickling issues in parallel mode."""
        return MarketDatabase(self.db_path)

    @db.setter
    def db(self, value):
        """Setter for testing/mocking."""
        if hasattr(value, "db_path"):
            self.db_path = value.db_path
        # We don't store the connection object itself to maintain pickling compatibility

    def run_strategy(
        self,
        ticker,
        strategy_func,
        days=365,
        indicators_setup=None,
        strategy_kwargs=None,
    ):
        db = self.db
        manager = CachedStrategyManager(db)

        # This will hold the original metadata from the strategy function (e.g. b_em, b_r)
        strategy_result_meta = {}

        # Determine if we should look for or save to a parquet cache
        # Cache key is based on ticker and strategy name if scripted
        cache_dir = Path(get_paths()["data"]["cache"]) / "backtests"
        cache_path = None
        result_cache_path = None
        strategy_name = "unknown"
        if strategy_kwargs and (
            "entry_script" in strategy_kwargs or "dslx_source" in strategy_kwargs
        ):
            # Create a unique hash for the strategy logic
            strategy_source = strategy_kwargs.get("dslx_source") or (
                f"{strategy_kwargs.get('entry_script')}_{strategy_kwargs.get('exit_script')}"
            )
            strat_hash = hashlib.sha256(
                str(strategy_source).encode("utf-8")
            ).hexdigest()[:8]
            strategy_name = f"dsl_{strat_hash}"
            cache_dir.mkdir(parents=True, exist_ok=True)
            latest_date = db.get_latest_date(ticker) or "no_date"
            try:
                db_revision = Path(self.db_path).stat().st_mtime_ns
            except OSError:
                db_revision = 0
            cache_key = (
                f"{ticker}_{strategy_name}_{days}_{latest_date}_"
                f"{db_revision}_{self.RESULT_CACHE_VERSION}"
            )
            cache_path = cache_dir / f"{cache_key}.parquet"
            result_cache_path = cache_dir / f"{cache_key}.pkl"

        # Try loading from cache first
        if (
            cache_path
            and result_cache_path
            and cache_is_fresh(cache_path)
            and cache_is_fresh(result_cache_path)
        ):
            try:
                with result_cache_path.open("rb") as handle:
                    cached_results = pd.read_pickle(handle)
                if not isinstance(cached_results, dict):
                    raise ValueError("Invalid result cache payload")
                df = pd.read_parquet(cache_path)
                if df is None or df.empty:
                    df = None
                else:
                    cached_results = dict(cached_results)
                    cached_results["df"] = df
                    return cached_results
            except Exception as e:
                logger.warning("Failed to read cache %s: %s", cache_path, e)
                df = None
        else:
            df = None

        if df is None:
            if indicators_setup:
                df = manager.prepare_data(ticker, indicators_setup, days=days)
            else:
                df = db.get_ticker_data(ticker, days=days)

            if df is None or df.empty:
                return {"ticker": ticker, "error": f"No data for {ticker}"}
            df["Date"] = pd.to_datetime(df.get("Date", df.get("date")))
            df = df.sort_values("Date").reset_index(drop=True)
            kwargs = strategy_kwargs or {}

            is_scripted = False
            if hasattr(strategy_func, "__name__") and strategy_func.__name__ in {
                "scripted_strategy",
                "dslx_strategy",
            }:
                is_scripted = True
            elif hasattr(
                strategy_func, "__func__"
            ) and strategy_func.__func__.__name__ in {
                "scripted_strategy",
                "dslx_strategy",
            }:
                is_scripted = True

            if is_scripted:
                res = strategy_func(df, ticker=ticker, **kwargs)
            else:
                res = strategy_func(df, **kwargs)

            if res is None:
                return {"ticker": ticker, "error": "Strategy function returned None"}

            # Store the original result metadata (like b_em, b_r) for later merging
            if isinstance(res, dict):
                if "df" not in res or res["df"] is None or res["df"].empty:
                    return {
                        "ticker": ticker,
                        "error": "Empty dataframe after strategy run",
                    }
                df = res["df"]
                strategy_result_meta = res
            else:
                if res.empty:
                    return {
                        "ticker": ticker,
                        "error": "Empty dataframe after strategy run",
                    }
                df = res
                strategy_result_meta = {"df": df}

        if "Signal" in df.columns and "signal" not in df:
            df["signal"] = df["Signal"]
        if "signal" not in df.columns:
            return {"ticker": ticker, "error": "No signal col"}

        # Pull the hot columns into arrays once so the simulation loop does not
        # keep bouncing through pandas indexing machinery.
        if "Date" in df.columns:
            dates = pd.to_datetime(df["Date"], errors="coerce").to_numpy()
        else:
            dates = pd.to_datetime(df.get("date"), errors="coerce").to_numpy()

        price_series = df["Close"] if "Close" in df.columns else df["close"]
        prices = pd.to_numeric(price_series, errors="coerce").to_numpy(dtype="float64")
        exit_fill_prices = (
            pd.to_numeric(df["exit_fill_price"], errors="coerce").to_numpy(
                dtype="float64"
            )
            if "exit_fill_price" in df.columns
            else np.full(len(df), np.nan)
        )
        entry_fill_prices = (
            pd.to_numeric(df["entry_fill_price"], errors="coerce").to_numpy(
                dtype="float64"
            )
            if "entry_fill_price" in df.columns
            else np.full(len(df), np.nan)
        )
        signals = (
            pd.to_numeric(df["signal"], errors="coerce")
            .fillna(0)
            .astype(np.int8)
            .to_numpy()
        )
        executed_signals = np.zeros(len(df), dtype=np.int8)

        capital = self.initial_capital
        position = 0
        trades = []
        trade_points = []
        equity = [capital]
        max_equity = self.initial_capital
        mdd = 0
        for i, price in enumerate(prices):
            signal = signals[i]
            current_equity = capital + position * (price)
            equity.append(current_equity)

            # Simple Max Drawdown calculation
            if current_equity > max_equity:
                max_equity = current_equity
            dd = (max_equity - current_equity) / max_equity if max_equity > 0 else 0
            if dd > mdd:
                mdd = dd

            if signal == 1 and position == 0:
                entry_price = (
                    entry_fill_prices[i] if np.isfinite(entry_fill_prices[i]) else price
                )
                buy_price = entry_price * (1 + self.slippage_pct / 100)
                capital -= self.commission
                position = capital / buy_price
                capital = 0
                trades.append({"type": "BUY", "date": dates[i], "price": buy_price})
                executed_signals[i] = 1
            elif signal == -1 and position > 0:
                buy_trade = trades[-1]
                exit_price = (
                    exit_fill_prices[i] if np.isfinite(exit_fill_prices[i]) else price
                )
                sell_price = exit_price * (1 - self.slippage_pct / 100)
                capital = (position * sell_price) - self.commission
                position = 0
                profit = (sell_price - buy_trade["price"]) / buy_trade["price"]
                trades.append(
                    {
                        "type": "SELL",
                        "date": dates[i],
                        "price": sell_price,
                        "profit": profit,
                    }
                )
                trade_points.append(
                    {
                        "trade_index": len(trade_points) + 1,
                        "buy_date": (
                            pd.Timestamp(buy_trade["date"]).isoformat()
                            if not pd.isna(buy_trade["date"])
                            else ""
                        ),
                        "sell_date": (
                            pd.Timestamp(dates[i]).isoformat()
                            if not pd.isna(dates[i])
                            else ""
                        ),
                        "buy_price": round(float(buy_trade["price"]), 6),
                        "sell_price": round(float(sell_price), 6),
                        "gain_pct": round(float(profit * 100.0), 4),
                    }
                )
                executed_signals[i] = -1
            else:
                executed_signals[i] = 0

        # Preserve all entry conditions for forward-return analysis.  The
        # public ``signal`` column below contains only trades that the
        # one-position simulator executed, which would otherwise hide valid
        # setups occurring while an earlier position was still open.
        df["target_entry_signal"] = (signals == 1).astype(np.int8)
        df["target_entry_price"] = np.where(
            np.isfinite(entry_fill_prices), entry_fill_prices, prices
        )
        df["Signal"] = executed_signals
        df["signal"] = executed_signals

        final_val = capital + position * prices[-1]
        closed_trades = [t for t in trades if t["type"] == "SELL"]
        win_rate = 0
        profit_factor = 0
        sharpe = 0

        # Calculate Sharpe Ratio from equity curve
        equity_series = pd.Series(equity)
        if len(equity_series) > 1:
            daily_returns = equity_series.pct_change(fill_method=None).dropna()
            if daily_returns.std() > 0:
                # Annualized Sharpe (assuming 252 trading days)
                sharpe = round(
                    (daily_returns.mean() / daily_returns.std()) * np.sqrt(252), 2
                )

        if closed_trades:
            wins = [t for t in closed_trades if t["profit"] > 0]
            win_rate = round((len(wins) / len(closed_trades)) * 100, 2)

            gross_profits = sum([t["profit"] for t in closed_trades if t["profit"] > 0])
            gross_losses = abs(
                sum([t["profit"] for t in closed_trades if t["profit"] < 0])
            )
            profit_factor = (
                round(gross_profits / gross_losses, 2)
                if gross_losses > 0
                else (round(gross_profits, 2) if gross_profits > 0 else 0)
            )

        results = {
            "ticker": ticker,
            "final_value": final_val,
            "total_return_pct": round(
                ((final_val - self.initial_capital) / self.initial_capital) * 100, 2
            ),
            "num_trades": len(closed_trades),
            "win_rate_pct": win_rate,
            "profit_factor": profit_factor,
            "sharpe_ratio": sharpe,
            "max_drawdown_pct": round(mdd * 100, 2),
            "trade_points": trade_points,
            "df": df,
        }

        # Merge metadata from strategy result if available (like b_em, b_r)
        if isinstance(strategy_result_meta, dict):
            for k, v in strategy_result_meta.items():
                if k not in ["df"]:  # Don't overwrite the main df with metadata df
                    results[k] = v

        if cache_path and result_cache_path and not df.empty:
            try:
                df.to_parquet(cache_path, compression="snappy")
                cached_results = {k: v for k, v in results.items() if k != "df"}
                with result_cache_path.open("wb") as handle:
                    pd.to_pickle(cached_results, handle)
                trim_cache()
            except Exception as e:
                logger.warning(
                    "Failed to save result cache %s: %s", result_cache_path, e
                )

        return results

    def dslx_strategy(self, df, ticker, dslx_source, **_kwargs):
        """Produce historical entry/exit signals from one DSLX program."""
        result = backtest_signals(dslx_source, df, ticker=ticker)
        return {
            "df": result,
            "b_em": result["entry_condition"],
            "b_r": result["exit_condition"],
        }

    def scripted_strategy(
        self,
        df,
        ticker,
        entry_script,
        exit_script,
        manager=None,
        additional_indicators=None,
    ):
        if manager is None:
            db = MarketDatabase(self.db_path)
            manager = CachedStrategyManager(db)

        # Strategies may intentionally omit blocks (e.g., no EXIT or no FILTER).
        # Normalize absent/blank scripts to safe boolean expressions.
        entry_script = str(entry_script).strip() if entry_script is not None else ""
        exit_script = str(exit_script).strip() if exit_script is not None else ""
        if not entry_script:
            entry_script = "False"
        if not exit_script:
            exit_script = "False"

        # Be defensive with partially-defined DSL files (e.g. no EXIT section).
        entry_script = entry_script or "False"
        exit_script = exit_script or "False"

        df_eval = df.copy()
        df_eval.columns = [c.lower() for c in df_eval.columns]
        # Clean the copy to avoid duplicate labels error when we start adding indicators
        df_eval = df_eval.loc[:, ~df_eval.columns.duplicated()]
        # Track indicators we explicitly recompute so stale input columns are overwritten.
        forced_refresh_cols = set()

        def ensure_indicator(c):
            # Strip trailing _d[number] for indicator lookup
            base_c = re.sub(r"_d\d+$", "", c)

            slope_flip_match = re.fullmatch(r"(.+_slope)_cross_(up|down)", base_c)
            if slope_flip_match is not None:
                slope_base, direction = slope_flip_match.groups()
                ensure_indicator(slope_base)
                if slope_base in df_eval.columns:
                    slope_series = df_eval[slope_base]
                    slope_sign = pd.Series(
                        np.sign(slope_series), index=slope_series.index
                    )
                    prev_nonzero = slope_sign.replace(0, np.nan).ffill().shift(1)
                    if direction == "up":
                        df_eval[base_c] = (
                            ((slope_sign > 0) & (prev_nonzero < 0))
                            .fillna(False)
                            .astype(bool)
                        )
                    else:
                        df_eval[base_c] = (
                            ((slope_sign < 0) & (prev_nonzero > 0))
                            .fillna(False)
                            .astype(bool)
                        )
                    forced_refresh_cols.add(base_c)
                return

            # Slopes are derived values and must be recomputed from the current base series.
            # This avoids stale persisted columns (e.g. ema_200_slope accidentally matching ema_200).
            if base_c.endswith("_slope"):
                target_ind = base_c.replace("_slope", "")
                ensure_indicator(target_ind)
                if target_ind in df_eval.columns:
                    if any(x in target_ind for x in ["rsi", "stoch", "macd", "close"]):
                        df_eval[base_c] = manager.get_indicator(
                            df,
                            ticker,
                            calculate_linreg_slope,
                            f"{target_ind}_lr_slope",
                            series=df_eval[target_ind],
                            period=7,
                        )
                    else:
                        df_eval[base_c] = df_eval[target_ind].diff().fillna(0)
                    forced_refresh_cols.add(base_c)
                return

            if base_c not in df_eval.columns:
                if base_c in {"ha_open", "ha_high", "ha_low", "ha_close"}:
                    for name, series in _heikin_ashi_ohlc(df_eval).items():
                        df_eval[name] = series
                    return
                ema_source_match = re.fullmatch(
                    r"ema_(open|high|low|close|ha_open|ha_high|ha_low|ha_close)_(\d+)",
                    base_c,
                )
                if ema_source_match:
                    source_name, period_s = ema_source_match.groups()
                    if source_name.startswith("ha_"):
                        if source_name not in df_eval.columns:
                            for name, series in _heikin_ashi_ohlc(df_eval).items():
                                df_eval[name] = series
                        source_series = df_eval[source_name]
                    else:
                        source_series = df_eval[source_name]
                    df_eval[base_c] = manager.get_indicator(
                        df,
                        ticker,
                        calculate_ema,
                        base_c,
                        series=source_series,
                        period=int(period_s),
                    )
                elif re.match(r"ema_\d+", base_c):
                    df_eval[base_c] = manager.get_indicator(
                        df,
                        ticker,
                        calculate_ema,
                        base_c,
                        period=int(base_c.split("_")[1]),
                    )
                elif re.match(r"rsi_\d+", base_c):
                    df_eval[base_c] = manager.get_indicator(
                        df,
                        ticker,
                        calculate_rsi,
                        base_c,
                        period=int(base_c.split("_")[1]),
                    )
                elif re.fullmatch(
                    r"(?:avwap|anchored_vwap)_(low|high)_\d+",
                    base_c,
                ):
                    parts = base_c.split("_")
                    anchor = parts[-2]
                    lookback = int(parts[-1])
                    df_eval[base_c] = manager.get_indicator(
                        df,
                        ticker,
                        calculate_anchored_vwap,
                        f"anchored_vwap_{anchor}_{lookback}",
                        anchor=anchor,
                        lookback=lookback,
                    )
                elif re.match(r"rsi_ema_\d+_\d+", base_c):
                    # rsi_ema_14_10
                    parts = base_c.split("_")
                    df_eval[base_c] = manager.get_indicator(
                        df,
                        ticker,
                        calculate_rsi_ema,
                        base_c,
                        rsi_period=int(parts[2]),
                        ema_period=int(parts[3]),
                    )
                elif re.fullmatch(r"(?:supertrend|st)_\d+_\d+", base_c):
                    # st_10_4 or supertrend_10_4
                    parts = base_c.split("_")
                    p = int(parts[1])
                    m = float(parts[2])
                    df_eval[base_c] = manager.get_indicator(
                        df,
                        ticker,
                        calculate_supertrend,
                        f"supertrend_{p}_{m}",
                        period=p,
                        multiplier=m,
                    )
                elif base_c == "adx":
                    df_eval[base_c] = manager.get_indicator(
                        df, ticker, calculate_adx, base_c, period=14
                    )
                elif base_c in set(["st", "supertrend"]):
                    df_eval[base_c] = manager.get_indicator(
                        df,
                        ticker,
                        calculate_supertrend,
                        "supertrend_10_3.0",
                        period=10,
                        multiplier=3.0,
                    )
                elif base_c in ["macd", "macd_signal", "macd_hist"]:
                    res = manager.get_indicator(
                        df,
                        ticker,
                        calculate_macd,
                        "macd_all",
                        fast=12,
                        slow=26,
                        signal=9,
                    )
                    if isinstance(res, tuple) and len(res) == 3:
                        (
                            df_eval["macd"],
                            df_eval["macd_signal"],
                            df_eval["macd_hist"],
                        ) = res
                    elif not isinstance(res, tuple):
                        # If we accidentally have a single-return cache from earlier
                        df_eval["macd"] = res
                elif base_c in ["stoch_k", "stoch_d"]:
                    res = manager.get_indicator(
                        df,
                        ticker,
                        calculate_stochastic,
                        "stoch_all",
                        k_period=14,
                        d_period=3,
                    )
                    if isinstance(res, tuple) and len(res) == 2:
                        df_eval["stoch_k"], df_eval["stoch_d"] = res[0], res[1]
                elif base_c in ["stoch_rsi_k", "stoch_rsi_d"]:
                    res = manager.get_indicator(
                        df,
                        ticker,
                        calculate_stoch_rsi,
                        "stoch_rsi_all",
                        rsi_period=14,
                        stoch_period=14,
                        k_period=3,
                        d_period=3,
                    )
                    if isinstance(res, tuple) and len(res) == 2:
                        df_eval["stoch_rsi_k"], df_eval["stoch_rsi_d"] = res[0], res[1]
                elif base_c in ["tsi", "tsi_signal"]:
                    res = manager.get_indicator(
                        df,
                        ticker,
                        calculate_tsi,
                        "tsi_all",
                        long=25,
                        short=13,
                        signal=13,
                    )
                    if isinstance(res, tuple) and len(res) == 2:
                        df_eval["tsi"], df_eval["tsi_signal"] = res[0], res[1]
                elif base_c == "vol_ema_20":
                    # Simple volume smoothing
                    df_eval[base_c] = (
                        df_eval["volume"].ewm(span=20, adjust=False).mean()
                    )
                elif re.match(
                    r"(?:st|supertrend)_\d+_\d+_is_(green|red|flat|near_flat)",
                    base_c,
                ):
                    # Convenience support for Supertrend regime helpers, including flatness.
                    st_match = re.fullmatch(
                        r"((?:st|supertrend))_(\d+)_(\d+)_is_(green|red|flat|near_flat)",
                        base_c,
                    )
                    if st_match is not None:
                        _, period_s, mult_s, regime = st_match.groups()
                        period = int(period_s)
                        multiplier = float(mult_s)
                        res = manager.get_indicator(
                            df,
                            ticker,
                            calculate_supertrend,
                            f"supertrend_{period}_{multiplier}",
                            period=period,
                            multiplier=multiplier,
                        )
                        st_line = res[0] if isinstance(res, tuple) else res
                        if st_line is not None:
                            if regime == "green":
                                df_eval[base_c] = (df_eval["close"] > st_line).astype(
                                    float
                                )
                            elif regime == "red":
                                df_eval[base_c] = (df_eval["close"] < st_line).astype(
                                    float
                                )
                            elif regime == "flat":
                                df_eval[base_c] = (
                                    st_line.diff()
                                    .abs()
                                    .le(1e-9)
                                    .fillna(False)
                                    .astype(float)
                                )
                            else:
                                close_abs = df_eval["close"].abs().replace(0, np.nan)
                                df_eval[base_c] = (
                                    st_line.diff()
                                    .abs()
                                    .div(close_abs)
                                    .le(0.001)
                                    .fillna(False)
                                    .astype(float)
                                )
                        else:
                            df_eval[base_c] = 0.0

            # If it's a delayed primitive (e.g., ema_10_d1), create the shifted column
            # Special case for cross_up(a, b) and cross_down(a, b) which use _d1
            if c != base_c and c not in df_eval.columns:
                if base_c in df_eval.columns:
                    delay_match = re.search(r"_d(\d+)$", c)
                    if delay_match:
                        delay = int(delay_match.group(1))
                        df_eval[c] = df_eval[base_c].shift(delay)
            elif c == base_c and f"{c}_d1" not in df_eval.columns:
                # Always ensure _d1 exists for cross_up/down support if the base indicator is asked for
                df_eval[f"{c}_d1"] = df_eval[c].shift(1)

        def p(s):
            # Accept the readable condition syntax alongside legacy operators.
            for alias, operator in {
                "GT": ">",
                "GE": ">=",
                "GTE": ">=",
                "LT": "<",
                "LE": "<=",
                "LTE": "<=",
                "EQ": "==",
                "NE": "!=",
            }.items():
                s = re.sub(rf"\b{alias}\b", operator, s, flags=re.IGNORECASE)
            s = re.sub(
                r"\b(rsi|ema_(?:open|high|low|close))\s*\(\s*(\d+)\s*\)",
                lambda match: f"{match.group(1)}_{match.group(2)}",
                s,
                flags=re.IGNORECASE,
            )

            # 1. Expand aliases FIRST
            def sub_st(st_m):
                pv, mv, sv = st_m.group(1), st_m.group(2), st_m.group(3)
                ind = f"st_{pv}_{mv}"
                return f" (close > {ind}) " if "green" in sv else f" (close < {ind}) "

            # Record literal aliases before any mangling
            s = re.sub(r"\b(?:st|supertrend)_(\d+)_(\d+)_is_(green|red)\b", sub_st, s)
            s = s.replace("st_is_green", " (close > supertrend) ").replace(
                "st_is_red", " (close < supertrend) "
            )

            # 2. Shifting helper
            def _shift(expr, delay):
                def repl(m):
                    word = m.group(1).lower()
                    if word in [
                        "and",
                        "or",
                        "not",
                        "true",
                        "false",
                        "cross_up",
                        "cross_down",
                        "was_true",
                        "within",
                        "between",
                    ]:
                        return word
                    if word.isdigit():
                        return word
                    # Don't double-suffix if it already has one
                    if f"_d{delay}" in word:
                        return word
                    return f"{word}_d{delay}"

                return re.sub(r"([a-z][a-z0-9_]*)\b", repl, expr)

            def _split_args(raw: str) -> list[str]:
                parts: list[str] = []
                depth = 0
                buf: list[str] = []
                for ch in raw:
                    if ch == "," and depth == 0:
                        item = "".join(buf).strip()
                        if item:
                            parts.append(item)
                        buf = []
                        continue
                    if ch == "(":
                        depth += 1
                    elif ch == ")" and depth > 0:
                        depth -= 1
                    buf.append(ch)
                item = "".join(buf).strip()
                if item:
                    parts.append(item)
                return parts

            def _parse_bound(token: str) -> int:
                cleaned = token.strip().lower()
                if cleaned == "now":
                    return 0
                return max(0, int(cleaned))

            # 3. Expansion helpers
            def handle_cross(m):
                content = m.group(0).split("(", 1)[1].rsplit(")", 1)[0]
                mode = "cross_up" if "cross_up" in m.group(0) else "cross_down"
                parts = content.split(",", 1)
                a, b = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "0.5")
                ad, bd = _shift(a, 1), _shift(b, 1)
                # Standard crossing semantics: compare current and previous bars on both sides.
                if mode == "cross_up":
                    return f"((({a}) > ({b})) & (({ad}) <= ({bd})))"
                return f"((({a}) < ({b})) & (({ad}) >= ({bd})))"

            def handle_wt(m):
                content = m.group(0).split("(", 1)[1].rsplit(")", 1)[0]
                parts = _split_args(content)
                if len(parts) < 2:
                    return "False"
                e, d = parts[0].strip(), parts[1].strip()
                # Check for nested logic or simple name
                return f"({_shift(e, int(d))})"

            def handle_within(m):
                content = m.group(0).split("(", 1)[1].rsplit(")", 1)[0]
                parts = _split_args(content)
                if len(parts) < 2:
                    return "False"
                expr = parts[0].strip()
                if len(parts) == 2:
                    start, end = 0, _parse_bound(parts[1])
                else:
                    start, end = sorted(
                        (_parse_bound(parts[1]), _parse_bound(parts[2]))
                    )
                if end < start:
                    return "False"
                lookbacks = range(start, end + 1)
                terms = [
                    f"({expr})" if delay == 0 else f"({_shift(expr, delay)})"
                    for delay in lookbacks
                ]
                return f"({' | '.join(terms)})"

            s = re.sub(r"\bcross_up\s*\((?:[^()]+|\([^()]*\))+\)", handle_cross, s)
            s = re.sub(r"\bcross_down\s*\((?:[^()]+|\([^()]*\))+\)", handle_cross, s)
            s = re.sub(r"\bwas_true\s*\((?:[^()]+|\([^()]*\))+\)", handle_wt, s)
            s = re.sub(
                r"\b(?:within|between)\s*\((?:[^()]+|\([^()]*\))+\)",
                handle_within,
                s,
            )

            # 4. Final Cleanup
            s = s.lower()
            # Replace 'and'/'or' with '&'/'|' but only if not part of a symbol
            s = re.sub(r"\band\b", " & ", s).replace("  ", " ")
            s = re.sub(r"\bor\b", " | ", s).replace("  ", " ")
            s = re.sub(r"\btrue\b", "True", s)
            s = re.sub(r"\bfalse\b", "False", s)

            # 5. Comparison Normalization
            # Ensure we wrap comparison expressions in parentheses for bitwise order of operations.
            # This avoids 'BoolOp' errors in pd.eval engine='python'
            # Note: We look for [symbol/number] [op] [symbol/number]
            comp_pat = r"([a-z0-9_][a-z0-9_.]*(?:\s*[<>!=]=?|>=|<=)\s*[a-z0-9._]+)"

            # But don't wrap if already wrapped
            def wrap_comp(m):
                expr = m.group(1).strip()
                # If it's already got a paren on either side in the full string, skip?
                # Better: wrap everything, pd.eval handles nested parens fine.
                return f"({expr})"

            s = re.sub(comp_pat, wrap_comp, s)

            # Normalize boolean-style comparisons emitted by aliases, e.g.
            # ((close > st_10_4)) == 1  -> (close > st_10_4)
            # ((close > st_10_4)) == 0  -> ~(close > st_10_4)
            s = re.sub(
                r"\(\s*(\([^()]+\s*(?:[<>!=]=?|>=|<=)\s*[^()]+\))\s*\)\s*==\s*1\b",
                r"\1",
                s,
            )
            s = re.sub(
                r"\(\s*(\([^()]+\s*(?:[<>!=]=?|>=|<=)\s*[^()]+\))\s*\)\s*==\s*0\b",
                r"~\1",
                s,
            )

            # Literals
            s = re.sub(
                r"\b(\d+(?:\.\d+)?)([km])\b",
                lambda m: str(
                    int(float(m.group(1)) * (1000 if m.group(2) == "k" else 1000000))
                ),
                s,
            )

            # Manglings - BE CAREFUL HERE. We don't want to mangle st_10_4 into st_10_d1
            # Only mangle [word]_d[N]_d[M] or simple [num]_d[N]
            s = re.sub(r"(\d+\.\d+)_d\d+", r"\1", s)
            s = (
                s.replace("c(lose", "close")
                .replace("h(igh", "high")
                .replace("l(ow", "low")
                .replace("o(pen", "open")
            )

            # Standard comparison wrapping (adds parens around simple comparisons)
            # This is risky for complex DSL names. Let's skip it if we have underscores in both sides
            # comp_regex = r'\b(?!(?:and|or|not|&|\|)\b)([a-z][a-z0-9._]*\s*(?:[<>!=]+|>=|<=)\s*[0-9.a-z_]+)\b'
            # s = re.sub(comp_regex, r'(\1)', s)

            # Balance check / space normalization
            s = s.replace("  ", " ").strip()
            return s

        # Pre-process scripts to handle cross_up/down and suffixes
        e_s = p(entry_script)
        r_s = p(exit_script)

        # Discover all symbols including those with _d[N] suffixes
        symbols_to_ensure = set(re.findall(r"[a-z][a-z_0-9]*", e_s + " " + r_s))

        # Sort so we calculate base indicators BEFORE their delayed versions
        # Ensure we capture st_10_4 if it appeared in the translation
        for c in sorted(list(symbols_to_ensure), key=lambda x: "_d" in x):
            if c in [
                "and",
                "or",
                "supertrend",
                "close",
                "open",
                "high",
                "low",
                "volume",
                "date",
                "st",
            ]:
                continue
            try:
                ensure_indicator(c)
            except KeyError:
                pass

        # Double check for common supertrend patterns that might have been expanded
        for c in list(symbols_to_ensure):
            if re.match(r"st_\d+_\d+", c) and c not in df_eval.columns:
                ensure_indicator(c)

        # Also ensure any additional indicators needed (e.g. for ribbons) are calculated.
        if additional_indicators:
            for c in additional_indicators:
                try:
                    ensure_indicator(c.lower())
                except KeyError:
                    pass

        # Guard: skip empty or whitespace-only expressions
        if not e_s or not e_s.strip():
            logger.error(
                "ERROR_IN_EVAL: Entry expression is empty after DSL parsing. Skipping ticker."
            )
            logger.debug("TRANSFORMED ENTRY: %s", e_s)
            logger.debug("TRANSFORMED EXIT:  %s", r_s)
            return None
        if not r_s or not r_s.strip():
            logger.error(
                "ERROR_IN_EVAL: Exit expression is empty after DSL parsing. Skipping ticker."
            )
            logger.debug("TRANSFORMED ENTRY: %s", e_s)
            logger.debug("TRANSFORMED EXIT:  %s", r_s)
            return None

        try:
            # We use engine='python' and parser='python' to allow python-style keywords
            # and avoid conflicts with ticker symbols that are also pandas/numexpr keywords.
            # However, we MUST use bitwise operators (&, |) for series logic
            # as 'and'/'or' are not supported for Series evaluation in pd.eval().
            logger.debug("DEBUG_EXPR_ENTRY: %s", e_s)
            b_em = df_eval.eval(e_s, engine="python", parser="python")
            logger.debug("DEBUG_EXPR_EXIT: %s", r_s)
            b_r = df_eval.eval(r_s, engine="python", parser="python")

            # pd.eval can return scalar bools for constant expressions like "False".
            # Normalize both masks to per-row boolean Series for downstream indexing.
            if not isinstance(b_em, pd.Series):
                b_em = pd.Series([bool(b_em)] * len(df_eval), index=df_eval.index)
            else:
                b_em = b_em.fillna(False).astype(bool)

            if not isinstance(b_r, pd.Series):
                b_r = pd.Series([bool(b_r)] * len(df_eval), index=df_eval.index)
            else:
                b_r = b_r.fillna(False).astype(bool)
        except Exception as e:
            # Output the transformed scripts to identify EXACTLY which character is failing
            logger.error("ERROR_IN_EVAL: %s", e)
            logger.debug("TRANSFORMED ENTRY: %s", e_s)
            logger.debug("TRANSFORMED EXIT:  %s", r_s)
            logger.exception("Eval traceback:")
            return None

        # Core alignment
        df = df.copy()
        # Transfer all newly calculated indicators from df_eval back to df
        for col in forced_refresh_cols:
            if col in df_eval.columns:
                df[col] = df_eval[col]
        for col in df_eval.columns:
            if col not in df.columns:
                df[col] = df_eval[col]

        # Store raw condition states for visualization
        df["entry_condition"] = b_em
        df["exit_condition"] = b_r

        df["signal"] = 0
        df.loc[b_em, "signal"] = 1
        df.loc[b_r, "signal"] = -1
        return {"df": df}

    def run_parallel_backtest(
        self,
        tickers,
        base_strategy,
        days=365,
        indicators_setup=None,
        strategy_kwargs=None,
        max_workers=None,
        show_progress=True,
        progress_label=None,
        task_timeout_seconds=120,
        progress_callback=None,
        executor_mode="auto",
        cancel_event=None,
    ):
        import concurrent.futures
        import os
        import time
        from concurrent.futures.process import BrokenProcessPool

        results = []

        def is_cancelled() -> bool:
            return bool(cancel_event is not None and cancel_event.is_set())

        tickers = list(tickers)
        total = len(tickers)
        desc = progress_label or getattr(base_strategy, "__name__", "Backtest")
        if max_workers is None:
            # The workload is mostly network/SQLite bound, so a small cap keeps
            # the machine responsive and avoids swamping yfinance with too many
            # concurrent workers.
            max_workers = min(8, max(2, os.cpu_count() or 4))
        logger.info(
            "Parallel backtest using %d workers for %d tickers", max_workers, total
        )
        tqdm_cls = None
        if show_progress:
            try:
                from tqdm import tqdm as tqdm_cls  # type: ignore
            except Exception:
                tqdm_cls = None

        pbar = (
            tqdm_cls(
                total=total,
                desc=str(desc),
                unit="ticker",
                leave=False,
                file=sys.__stderr__,
                dynamic_ncols=True,
                mininterval=0.5,
            )
            if (tqdm_cls and total > 0)
            else None
        )
        if show_progress and pbar is None:
            logger.info("tqdm is unavailable; falling back to silent progress mode")
        if progress_callback is not None:
            try:
                progress_callback(
                    {
                        "job": "backtest",
                        "phase": "starting",
                        "pct": 2.0,
                        "detail": f"Queueing {total} tickers",
                        "label": progress_label or "Backtest",
                        "active": True,
                    }
                )
            except Exception:
                pass
        normalized_executor_mode = str(executor_mode or "auto").strip().lower()
        if normalized_executor_mode not in {"auto", "thread", "process"}:
            raise ValueError(f"Unsupported executor_mode: {executor_mode}")

        use_processes = False
        if normalized_executor_mode == "process":
            use_processes = True
        elif normalized_executor_mode == "thread":
            use_processes = False
        elif (
            strategy_kwargs
            and "entry_script" in strategy_kwargs
            and "exit_script" in strategy_kwargs
        ):
            use_processes = True

        def _is_broken_process_pool(exc: Exception) -> bool:
            if isinstance(exc, BrokenProcessPool):
                return True
            message = str(exc).lower()
            return (
                "process pool is not usable anymore" in message
                or "child process terminated abruptly" in message
            )

        def _publish_ticker_progress(
            ticker: str,
            result: dict[str, object],
            completed_count: int,
        ) -> None:
            if pbar is not None:
                pbar.update(1)
            if progress_callback is not None:
                pct = 5.0 + ((completed_count / max(1, total)) * 88.0)
                ticker_payload = {
                    "ticker": ticker,
                    "completed": completed_count,
                    "total": total,
                }
                ticker_payload.update(
                    {
                        "ticker": result.get("ticker", ticker),
                        "error": result.get("error"),
                        "return_pct": result.get("total_return_pct"),
                        "win_rate_pct": result.get("win_rate_pct"),
                        "profit_factor": result.get("profit_factor"),
                        "sharpe": result.get("sharpe_ratio"),
                        "max_dd_pct": result.get("max_drawdown_pct"),
                        "trades": result.get("num_trades"),
                        "trade_points": result.get("trade_points") or [],
                    }
                )
                try:
                    progress_callback(
                        {
                            "job": "backtest",
                            "phase": "running",
                            "pct": pct,
                            "detail": f"{completed_count}/{total} tickers complete",
                            "label": progress_label or "Backtest",
                            "active": True,
                            "payload": {
                                "completed": completed_count,
                                "total": total,
                                "ticker_result": ticker_payload,
                            },
                        }
                    )
                except Exception:
                    pass

        def _run_ticker_inline(ticker: str) -> dict[str, object]:
            try:
                if use_processes:
                    result = self.run_strategy(
                        ticker=ticker,
                        strategy_func=self.scripted_strategy,
                        days=days,
                        indicators_setup=indicators_setup,
                        strategy_kwargs=strategy_kwargs,
                    )
                else:
                    result = self.run_strategy(
                        ticker=ticker,
                        strategy_func=base_strategy,
                        days=days,
                        indicators_setup=indicators_setup,
                        strategy_kwargs=strategy_kwargs,
                    )
                return dict(result)
            except Exception as exc:
                return {"ticker": ticker, "error": str(exc)}

        def _finish_inline_fallback(
            remaining_tickers: list[str], completed_count: int
        ) -> int:
            logger.warning(
                "Process pool became unusable; falling back to inline execution for %d remaining tickers",
                len(remaining_tickers),
            )
            for fallback_ticker in remaining_tickers:
                if is_cancelled():
                    break
                inline_result = _run_ticker_inline(fallback_ticker)
                results.append(inline_result)
                completed_count += 1
                _publish_ticker_progress(
                    fallback_ticker,
                    inline_result,
                    completed_count,
                )
            return completed_count

        executor_cls = (
            concurrent.futures.ProcessPoolExecutor
            if use_processes
            else concurrent.futures.ThreadPoolExecutor
        )
        executor = executor_cls(max_workers=max_workers)
        try:
            worker = (
                _worker_run_remote_scripted if use_processes else _worker_run_remote
            )
            worker_args = (
                self.db_path,
                self.initial_capital,
                self.commission,
                self.slippage_pct,
                days,
                indicators_setup,
                strategy_kwargs,
            )
            future_to_ticker = {}
            completed = 0
            submit_failed = False
            for t in tickers:
                if is_cancelled():
                    break
                try:
                    if use_processes:
                        future = executor.submit(worker, t, *worker_args)
                    else:
                        future = executor.submit(
                            worker,
                            t,
                            *worker_args[:4],
                            base_strategy,
                            *worker_args[4:],
                        )
                except Exception as exc:
                    if use_processes and _is_broken_process_pool(exc):
                        submit_failed = True
                        completed = _finish_inline_fallback(
                            list(tickers),
                            completed,
                        )
                        break
                    raise
                future_to_ticker[future] = t
            running_times = {}
            pending = set(future_to_ticker)
            while pending and not submit_failed and not is_cancelled():
                done, _ = concurrent.futures.wait(
                    pending,
                    timeout=1.0,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                now = time.monotonic()
                fell_back_to_inline = False

                for future in pending:
                    if future.running() and future not in running_times:
                        running_times[future] = now

                for future in done:
                    pending.discard(future)
                    running_times.pop(future, None)
                    ticker = future_to_ticker[future]
                    try:
                        result = future.result()
                    except Exception as exc:
                        if use_processes and _is_broken_process_pool(exc):
                            remaining_tickers = [
                                queued_ticker
                                for queued_ticker in tickers
                                if queued_ticker == ticker
                                or queued_ticker
                                in {future_to_ticker[item] for item in pending}
                            ]
                            for pending_future in list(pending):
                                pending_future.cancel()
                            pending.clear()
                            running_times.clear()
                            completed = _finish_inline_fallback(
                                remaining_tickers,
                                completed,
                            )
                            fell_back_to_inline = True
                            break
                        result = {"ticker": ticker, "error": str(exc)}
                    results.append(result)
                    completed += 1
                    _publish_ticker_progress(ticker, result, completed)

                if fell_back_to_inline:
                    break

                if task_timeout_seconds is not None and pending:
                    timed_out = [
                        future
                        for future in list(pending)
                        if future in running_times
                        and now - running_times[future] >= task_timeout_seconds
                    ]
                    for future in timed_out:
                        pending.discard(future)
                        running_times.pop(future, None)
                        ticker = future_to_ticker[future]
                        logger.warning(
                            "Backtest timed out for %s after %.0f seconds",
                            ticker,
                            task_timeout_seconds,
                        )
                        results.append(
                            {
                                "ticker": ticker,
                                "error": f"Timed out after {task_timeout_seconds} seconds",
                            }
                        )
                        completed += 1
                        _publish_ticker_progress(
                            ticker,
                            {
                                "ticker": ticker,
                                "error": f"Timed out after {task_timeout_seconds} seconds",
                            },
                            completed,
                        )
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        if pbar is not None:
            pbar.close()
        if progress_callback is not None:
            try:
                progress_callback(
                    {
                        "job": "backtest",
                        "phase": "cancelled" if is_cancelled() else "done",
                        "pct": (
                            5.0 + ((completed / max(1, total)) * 88.0)
                            if is_cancelled()
                            else 100.0
                        ),
                        "detail": (
                            f"Stopped after {completed}/{total} tickers"
                            if is_cancelled()
                            else f"{completed}/{total} tickers complete"
                        ),
                        "label": progress_label or "Backtest",
                        "active": False,
                    }
                )
            except Exception:
                pass
        return results


def rsi_strategy(df, p=14, os=30):
    rsi = calculate_rsi(df, p)
    df["signal"] = 0
    df.loc[rsi < os, "signal"] = 1
    return df


def ema_cross_strategy(df, f=20, s=50):
    f_e = calculate_ema(df, f)
    s_e = calculate_ema(df, s)
    df["signal"] = 0
    df.loc[(f_e > s_e) & (f_e.shift(1) <= s_e.shift(1)), "signal"] = 1
    df.loc[(f_e < s_e) & (f_e.shift(1) >= s_e.shift(1)), "signal"] = -1
    return df


def ema_supertrend_strategy(df, f=10, s=30, st_p=10, st_m=3.0):
    price = "Close" if "Close" in df else "close"
    f_e = calculate_ema(df[price], f)
    s_e = calculate_ema(df[price], s)
    st = calculate_supertrend(df, st_p, st_m)[0]
    df["signal"] = 0
    df.loc[(f_e > s_e) & (df[price] > st), "signal"] = 1
    df.loc[(f_e < s_e) | (df[price] < st), "signal"] = -1
    return df
