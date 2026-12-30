"""Entry point for Stock Screener CLI."""

import argparse
import io
import json
import re
import sys
from pathlib import Path

from typing import Optional

# Fix CSV handling and Unicode output on Windows

if sys.stdout.encoding and sys.stdout.encoding.lower() == "utf-8":

    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

else:

    sys.stdout = io.TextIOWrapper(
        sys.stdout.buffer, encoding=sys.stdout.encoding or "utf-8", errors="replace"
    )


import pandas as pd

from tqdm import tqdm


from ETF_screener.database import MarketDatabase
from ETF_screener.backtester import Backtester
from ETF_screener.etf_discovery import ETFDiscovery
from ETF_screener.delisting_tracker import DelistingTracker

from ETF_screener.indicators import (
    add_indicators,
    calculate_consecutive_streak,
    calculate_ema,
)
from ETF_screener.market_data_provider import create_market_data_provider

from ETF_screener.hotlist import generate_hotlist
from ETF_screener.plotter_plotly import InteractivePlotter
from ETF_screener.query_service import MarketQueryService, render_query_result
from ETF_screener.screener import StockScreener
from ETF_screener.dsl_parser import parse_strategy_scripts

from ETF_screener.strategy_manager import CachedStrategyManager

from ETF_screener.storage import ParquetStorage

from ETF_screener.xetra_extractor import XETRETFExtractor


def parse_volume(volume_str: str) -> int:
    """

    Parse volume string with K/M suffixes.



    Examples:

        "100K" -> 100000

        "1.5M" -> 1500000

        "50000" -> 50000



    Args:

        volume_str: Volume string with optional K/M suffix



    Returns:

        Volume as integer



    Raises:

        ValueError: If format is invalid

    """

    volume_str = volume_str.strip().upper()

    if volume_str.endswith("K"):

        try:

            return int(float(volume_str[:-1]) * 1_000)

        except ValueError:

            raise ValueError(f"Invalid volume format: {volume_str}")

    elif volume_str.endswith("M"):

        try:

            return int(float(volume_str[:-1]) * 1_000_000)

        except ValueError:

            raise ValueError(f"Invalid volume format: {volume_str}")

    else:

        try:

            return int(volume_str)

        except ValueError:

            raise ValueError(f"Invalid volume format: {volume_str}")


def evaluate_condition(value: float, operator: str, threshold: float) -> bool:
    """

    Evaluate a numeric condition.



    Args:

        value: Value to check

        operator: Operator ('gt', 'gte', 'lt', 'lte', 'eq', 'ne')

        threshold: Threshold value to compare against



    Returns:

        True if condition is met, False otherwise

    """

    if pd.isna(value):
        return False

    value = float(value)
    threshold = float(threshold)
    if operator == "gt":
        return value > threshold
    if operator == "gte":
        return value >= threshold
    if operator == "lt":
        return value < threshold
    if operator == "lte":
        return value <= threshold
    if operator == "eq":
        return abs(value - threshold) < 0.0001
    if operator == "ne":
        return abs(value - threshold) >= 0.0001
    return False


def run_query_cli(
    *,
    dataset: str,
    ticker: str | None = None,
    source: str | None = None,
    signal: str | None = None,
    min_reliability: float | None = None,
    signal_age_max: int | None = None,
    label: str | None = None,
    days: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    columns: str | None = None,
    limit: int | None = None,
    sort_by: str | None = None,
    output_format: str = "table",
    output_path: str | None = None,
) -> None:
    """Run a structured data query against the shared query service."""
    service = MarketQueryService()
    result = service.run_query(
        dataset,
        ticker=ticker,
        source=source,
        signal=signal,
        min_reliability=min_reliability,
        signal_age_max=signal_age_max,
        label=label,
        days=days,
        start_date=start_date,
        end_date=end_date,
        columns=columns,
        limit=limit,
        sort_by=sort_by,
    )
    rendered = render_query_result(result, output_format=output_format)

    if output_path:
        output_file = Path(output_path)
        output_file.parent.mkdir(parents=True, exist_ok=True)
        output_file.write_text(rendered, encoding="utf-8")
        print(f"Wrote query output to {output_file}")
        return

    print(rendered)


def fetch_and_analyze(
    symbols: list[str],
    days: int = 365,
    interval: str = "1d",
    api_key: Optional[str] = None,
    data_dir: str = "data",
    plot_dir: str = "plots",
    use_db: bool = True,
    source: str = "yfinance",
    plot_format: str = "html",
    quiet: bool = False,
    clean_plots: bool = True,
    plot_results: bool = False,
) -> None:
    """
    Fetch market data, calculate indicators, save to storage, and generate plots.

    Args:
        symbols: List of ticker symbols to fetch
        days: Number of days of historical data
        api_key: Finnhub API key (only for Finnhub source)
        data_dir: Directory to store parquet files
        plot_dir: Directory to store plots
        use_db: Store data in SQLite database
        source: Data source ('yfinance' or 'finnhub')
        plot_format: Output format for plots ('html')
        quiet: Suppress all output except progress bar
        clean_plots: Wipe the plot directory before starting
        plot_results: Whether to generate plots
    """

    try:
        interval = interval.lower()
        if interval not in {"1d", "4h"}:
            raise ValueError("Only 1d and 4h intervals are supported by this command")
        if interval != "1d" and source.lower() != "yfinance":
            raise ValueError("Intraday intervals require --source yfinance")
        if interval != "1d" and data_dir == "data":
            data_dir = str(Path(data_dir) / interval)

        # Wipe plots if requested and plot_results is True
        if clean_plots and plot_results and Path(plot_dir).exists():
            if not quiet:
                print(f"Cleaning plots directory: {plot_dir}...")
            # Keep index.html and plot_manifest.json if they exist, but delete .html files
            for f in Path(plot_dir).glob("*"):
                if f.name not in ["index.html", "plot_manifest.json"]:
                    if f.is_file():
                        f.unlink()

        # Initialize fetcher based on source

        if source.lower() == "finnhub":

            if not quiet:
                print("Initializing Finnhub fetcher...")

            fetcher = create_market_data_provider("finnhub", api_key=api_key)

        else:

            if not quiet:
                print("Initializing Yahoo Finance fetcher...")

            fetcher = create_market_data_provider("yahoo")

        # Fetch data for all symbols

        if not quiet:
            print(
                f"Fetching {interval} data for {len(symbols)} tickers "
                f"(past {days} days)..."
            )

        if source.lower() == "yfinance":
            etf_data = fetcher.fetch_multiple_etfs(symbols, days=days, quiet=quiet)
        else:
            etf_data = fetcher.fetch_multiple_etfs(symbols, days=days, quiet=quiet)

        if not etf_data:

            if not quiet:
                print("No data fetched. Exiting.")

            return

        # Add indicators

        if not quiet:
            print("Calculating indicators (EMA 50, Supertrend)...")

        for symbol, df in etf_data.items():

            etf_data[symbol] = add_indicators(df)

        # Save to database if enabled

        if use_db and interval != "1d":
            if not quiet:
                print(
                    "Skipping SQLite storage for intraday data; "
                    f"writing {interval} candles to parquet only."
                )
            use_db = False

        if use_db:

            if not quiet:
                print("Storing data in SQLite database...")

            db = MarketDatabase()

            for symbol, df in etf_data.items():

                db.insert_dataframe(df, symbol)

            db.close()

        # Save to parquet

        if not quiet:
            print("Saving data to parquet files...")

        storage = ParquetStorage(data_dir=data_dir)

        storage.save_multiple_etfs(etf_data)

        # Generate plots
        if plot_results:
            plotter = InteractivePlotter(output_dir=plot_dir)
            for symbol, df in etf_data.items():
                plotter.plot_etf_analysis(df, symbol)

        if not quiet:
            print("\n" + "=" * 121)
            print(
                f"{'TICKER':<12} | {'PRICE':<10} | {'EMA 50':<10} | {'MACD':<8} | {'SIGNAL':<8} | {'BUY':<4} | {'SELL':<4} | {'TREND'}"
            )
            print("-" * 121)

            for symbol, df in etf_data.items():
                buy_signals = (df["Signal"] == 1).sum()
                sell_signals = (df["Signal"] == -1).sum()
                # Use explicit column matching to avoid case issues
                latest_row = df.iloc[-1]
                latest_price = latest_row.get("Close", 0.0)
                latest_ema = latest_row.get("EMA_50", 0.0)

                # Dynamic matching for MACD columns
                macd_val = 0.0
                sig_val = 0.0
                for col in df.columns:
                    if col.lower() == "macd":
                        macd_val = latest_row[col]
                    if col.lower() == "macd_signal":
                        sig_val = latest_row[col]

                # Simple trend indicator (with 2% buffer)
                trend = "UP" if latest_price > (latest_ema * 1.02) else "DOWN"
                trend_color = "\033[92m" if trend == "UP" else "\033[91m"
                reset = "\033[0m"

                print(
                    f"{symbol:<12} | {latest_price:>10.4f} | {latest_ema:>10.4f} | {macd_val:>8.4f} | {sig_val:>8.4f} | {buy_signals:>4} | {sell_signals:>4} | {trend_color}{trend:<5}{reset}"
                )

            print("=" * 121 + "\n")

    except Exception as e:

        if not quiet:
            print(f"Error: {str(e)}", file=sys.stderr)

        sys.exit(1)


def list_saved_etfs(data_dir: str = "data") -> None:
    """
    List all saved tickers in parquet storage and show database statistics.

    Args:
        data_dir: Directory containing parquet files
    """
    # Show Database Stats first
    try:
        db = MarketDatabase()
        db_tickers = db.get_tickers()
        print("\n[DATABASE] Database Statistics:")
        print(f"  - Total Tickers: {len(db_tickers)}")
        print(f"  - DB Path: {db.db_path}\n")
        db.close()
    except Exception as e:
        print(f"[ERROR] Could not read database stats: {e}")

    # Show Parquet Files (Legacy format)
    storage = ParquetStorage(data_dir=data_dir)
    etfs = storage.list_available_etfs()

    if etfs:
        print(f"Available Parquet Files in {data_dir}:")
        for symbol in etfs:
            df = storage.load_etf_data(symbol)
            if df is not None and not df.empty:
                print(
                    f"  {symbol}: {len(df)} rows, {df['Date'].min().date()} to {df['Date'].max().date()}"
                )
    else:
        print(f"No market data Parquet files found in {data_dir}")


def screen_etfs(
    symbols: Optional[list[str]] = None,
    nof_etfs: Optional[int] = None,
    min_avg_volume: int = 10_000_000,
    days: int = 10,
    days_to_keep: int = 365,
    api_key: Optional[str] = None,
    strategy_path: Optional[str] = None,
    format_name: str = "default",
    data_dir: str = "data",
    filter_swing: bool = False,
    swing_pullback: float = 2.0,
    supertrend_filter: Optional[str] = None,
    timeframe: str = "1D",
    st_period: int = 10,
    st_multiplier: float = 3.0,
    red_streak_min: int = 0,
    conditions: Optional[dict] = None,
    name_filter: Optional[str] = None,
    plot_results: bool = False,
    plot_dir: str = "plots",
    plot_format: str = "html",
    clean_plots: bool = False,
    quiet: bool = False,
) -> None:
    """

    Screen tickers by volume criteria. Fetches from online if not in cache (DB).

    Stores fetched data in DB as cache for future runs. Returns ALL matching tickers.



    Args:

        symbols: List of ticker symbols to screen (if None, screens all from etfs.json)

        nof_etfs: Ignored - returns ALL ETFs matching criteria

        min_avg_volume: Minimum average volume in shares

        days: Number of days to analyze

        days_to_keep: Unused - data persisted in DB as cache

        api_key: Finnhub API key

        format_name: Output format (default, compact, detailed, swing)

        data_dir: Directory containing etfs.json file

        filter_swing: Filter for swing setups (price dipped to EMA50 in uptrend)

        swing_pullback: Minimum pullback % for swing filter

        supertrend_filter: Filter by Supertrend color ('green': price > supertrend, 'red': price < supertrend)

        timeframe: Timeframe for Supertrend ("1D" or "1W", default "1D")

        st_period: Supertrend ATR period (default 10)

        st_multiplier: Supertrend multiplier (default 3.0)
        red_streak_min: Minimum consecutive RED days to include (0 = all, 10+ = likely reversal)
        conditions: Dict of conditional filters {field: [(operator, threshold), ...]}
        name_filter: Substring to match against instrument name
        plot_results: Whether to generate plots for matched tickers
        plot_dir: Directory to save plots
        plot_format: Format for plots (html)
        clean_plots: Wipe the plot directory before starting
    """

    _ = nof_etfs

    try:
        # Wipe plots if requested and plot_results is True
        if clean_plots and plot_results and Path(plot_dir).exists():
            print(f"Cleaning plots directory: {plot_dir}...")
            # Keep index.html and plot_manifest.json if they exist
            for f in Path(plot_dir).glob("*"):
                if f.name not in ["index.html", "plot_manifest.json"]:
                    if f.is_file():
                        f.unlink()

        db = MarketDatabase()
        manager = CachedStrategyManager(db)

        if symbols:

            # Screen specific symbols

            print(
                f"Processing {len(symbols)} symbols (minimum 50 days for accurate EMA50)...\n"
            )

            to_fetch = []

            for symbol in symbols:

                if not db.ticker_exists(symbol):

                    to_fetch.append(symbol)

                else:

                    print(f"  [OK] {symbol} found in cache")

            if to_fetch:

                print(f"\nFetching {len(to_fetch)} missing from Yahoo Finance...")

                fetcher = create_market_data_provider()

                etf_data = fetcher.fetch_multiple_etfs(to_fetch, days=max(50, days))

                if etf_data:

                    print("Calculating indicators...")

                    for symbol, df in etf_data.items():
                        # Use cached manager for heavy calculations
                        setup = [
                            {
                                "name": "EMA_50",
                                "func": calculate_ema,
                                "params": {"period": 50},
                            }
                        ]
                        etf_data[symbol] = manager.prepare_data(
                            symbol, setup, days=max(50, days)
                        )

                    print("Storing in cache...")

                    for symbol, df in etf_data.items():

                        db.insert_dataframe(df, symbol)

                        print(f"  [OK] {symbol} cached")

        else:

            # Load all ETFs from config/etfs.json (preferred) or data/etfs.json (fallback)
            # NOTE: Update test_results references to new folder if used elsewhere in this file
            etfs_file = Path("config/etfs.json")
            if not etfs_file.exists():
                etfs_file = Path(data_dir) / "etfs.json"

            if not etfs_file.exists():

                print(f"Error: {etfs_file} not found. Run 'stock-screener discover' first.")

                db.close()

                return

            try:

                with open(etfs_file) as f:  # type: ignore[assignment]

                    etfs_data = json.load(f)  # type: ignore[arg-type]

                    available_symbols = list(etfs_data.keys())

                print(f"Scanning {len(available_symbols)} ETFs from etfs.json...")

                # Check which are already cached

                to_fetch = []

                cached_count = 0

                for symbol in available_symbols:

                    if not db.ticker_exists(symbol):

                        to_fetch.append(symbol)

                    else:

                        cached_count += 1

                print(f"  Found in cache: {cached_count}")

                print(f"  Need to fetch: {len(to_fetch)}")

                if to_fetch:

                    print(
                        f"\nFetching {len(to_fetch)} ETFs (minimum 50 days for accurate EMA50)..."
                    )

                    fetcher = create_market_data_provider()

                    etf_data = fetcher.fetch_multiple_etfs(to_fetch, days=max(50, days))

                    if etf_data:

                        print(f"\nCalculating indicators for {len(etf_data)} ETFs...")

                        for symbol, df in etf_data.items():

                            etf_data[symbol] = add_indicators(df)

                        print("Storing in cache...")

                        for symbol, df in etf_data.items():

                            db.insert_dataframe(df, symbol)

                        print(f"  [OK] Cached {len(etf_data)} new ETFs\n")

            except Exception as e:

                print(f"Error: {e}")

                db.close()

                return

        screener = StockScreener(db=db, api_key=api_key)

        print(
            f"Screening ALL ETFs (last {days} days, avg volume >= {min_avg_volume:,})...\n"
        )

        # Return ALL results matching criteria (no limit)

        results = screener.screen_by_volume(
            min_days=days,
            min_avg_volume=min_avg_volume,
            max_results=None,
            fetch_missing=False,
        )

        # Apply swing filter if requested

        if filter_swing and not results.empty:

            print(
                f"Filtering for swing setups (pullback >= {swing_pullback}%, price > Supertrend)...\n"
            )

            results = screener.filter_swing_setups(
                results,
                db=db,
                min_pullback=swing_pullback,
                max_distance_from_ema=5.0,
                require_green_supertrend=True,
                st_period=st_period,
                st_multiplier=st_multiplier,
                timeframe=timeframe,
            )

        # Apply supertrend color filter if requested
        if supertrend_filter and not results.empty:
            filtered_results = []
            updates_to_cache = {}

            # Identify if we can use cached values
            is_default_params = (
                timeframe == "1D" and st_period == 10 and st_multiplier == 3.0
            )

            for _, row in tqdm(
                results.iterrows(), total=len(results), desc="Checking Supertrend"
            ):
                ticker = row["ticker"]
                try:
                    # Check if Supertrend is already in results (from db.query_by_volume)
                    # and if we are using default parameters that match the cache
                    if (
                        is_default_params
                        and "supertrend" in row
                        and pd.notna(row["supertrend"])
                    ):
                        latest_close = row["latest_price"]
                        latest_st = row["supertrend"]

                        # Apply filter quickly using cached values
                        matches = False
                        if supertrend_filter == "green" and latest_close > latest_st:
                            matches = True
                        elif supertrend_filter == "red" and latest_close <= latest_st:
                            matches = True

                        if matches:
                            # We still need the streak, which requires historical data
                            # Fast Streak: only need a short lookback if we already trust the cache
                            hist_df = db.get_ticker_data(ticker, days=30)
                            if not hist_df.empty:
                                streak_days, streak_status = (
                                    calculate_consecutive_streak(hist_df)
                                )

                                # If red filter, check extra conditions
                                if (
                                    supertrend_filter == "red"
                                    and streak_days < red_streak_min
                                ):
                                    continue

                                row_copy = row.copy()
                                row_copy["streak_days"] = streak_days
                                row_copy["streak_status"] = streak_status
                                filtered_results.append(row_copy)
                            continue
                        else:
                            # If it doesn't match the filter based on cache, skip immediately
                            continue

                    # Fallback to full fetch and calculation if parameters differ or data missing
                    # Ensure we have enough data for Indicators (EMA 50 requires at least 50 bars)
                    lookback_days = 200 if timeframe == "1W" else 150
                    hist_df = db.get_ticker_data(ticker, days=lookback_days)
                    if hist_df.empty or len(hist_df) < 10:
                        continue

                    # Recalculate with new parameters and timeframe
                    hist_df = add_indicators(
                        hist_df,
                        st_period=st_period,
                        st_multiplier=st_multiplier,
                        timeframe=timeframe,
                    )
                    latest = hist_df.iloc[-1]

                    # Store in update queue
                    if timeframe == "1D" and st_period == 10 and st_multiplier == 3.0:
                        updates_to_cache[ticker] = hist_df

                    # Calculate RED/GREEN streak
                    streak_days, streak_status = calculate_consecutive_streak(hist_df)

                    # Apply filter
                    if (
                        supertrend_filter == "green"
                        and latest["Close"] > latest["Supertrend"]
                    ):
                        row_copy = row.copy()
                        row_copy["streak_days"] = streak_days
                        row_copy["streak_status"] = streak_status
                        filtered_results.append(row_copy)

                    elif (
                        supertrend_filter == "red"
                        and latest["Close"] <= latest["Supertrend"]
                    ):
                        row_copy = row.copy()
                        row_copy["streak_days"] = streak_days
                        row_copy["streak_status"] = streak_status
                        # Filter by red streak if specified
                        if streak_days >= red_streak_min:
                            filtered_results.append(row_copy)

                except Exception:
                    continue

            # Batch update the database for any newly calculated indicators
            if updates_to_cache:
                print(f"Updating cache for {len(updates_to_cache)} ETFs...")
                for t, df_to_cache in updates_to_cache.items():
                    db.insert_dataframe(df_to_cache, t)

            results = (
                pd.DataFrame(filtered_results) if filtered_results else pd.DataFrame()
            )

            if supertrend_filter == "green":

                print(
                    f"Filtering for GREEN Supertrend ({timeframe}, mult={st_multiplier})...\n"
                )

            elif supertrend_filter == "red":

                if red_streak_min > 0:

                    print(
                        f"Filtering for RED Supertrend ({timeframe}, mult={st_multiplier}) with RED streak >= {red_streak_min} days...\n"
                    )

                else:

                    print(
                        f"Filtering for RED Supertrend ({timeframe}, mult={st_multiplier})...\n"
                    )

        # Apply conditional filters if specified
        if conditions and not results.empty:
            for field, ops_list in conditions.items():
                if not ops_list:
                    continue

                filtered_results = []
                # Single TQDM for the field filtering
                for _, row in tqdm(
                    results.iterrows(),
                    total=len(results),
                    desc=f"Filtering {field}",
                    leave=False,
                ):
                    # If indicators aren't already in the row (from supertrend filter), fetch them
                    if field not in row or pd.isna(row[field]):
                        try:
                            ticker = row["ticker"]
                            hist_df = db.get_ticker_data(ticker, days=90)
                            if hist_df.empty or len(hist_df) < 10:
                                continue
                            hist_df = add_indicators(
                                hist_df,
                                st_period=st_period,
                                st_multiplier=st_multiplier,
                                timeframe=timeframe,
                            )
                            latest = hist_df.iloc[-1]
                            row = row.copy()
                            row["close"] = latest["Close"]
                            row["ema"] = latest["EMA_50"]
                            row["rsi"] = latest["RSI"]
                            row["macd"] = latest["MACD"]
                            row["tsi"] = latest["TSI"]
                            row["supertrend"] = latest["Supertrend"]

                            # Check if pullback_pct exists (from swing filter)
                            if "Pullback_Pct" in latest:
                                row["pullback"] = latest["Pullback_Pct"]

                            if "avg_vol" in row or "Avg Vol" in row:
                                row["volume"] = row.get(
                                    "avg_vol", row.get("Avg Vol", 0)
                                )
                        except Exception:
                            continue

                    # Apply all conditions for this field
                    passes_all = True
                    for operator, threshold in ops_list:
                        # Map field names to available columns (case-insensitive, with fallbacks)
                        field_value = None
                        if field == "close":
                            field_value = row.get("close") or row.get("Close")
                        elif field == "ema":
                            field_value = (
                                row.get("ema") or row.get("EMA_50") or row.get("ema_50")
                            )
                        elif field == "pullback":
                            field_value = row.get("pullback") or row.get("Pullback_Pct")
                        elif field == "volume":
                            field_value = (
                                row.get("volume")
                                or row.get("Avg Vol")
                                or row.get("avg_vol")
                                or row.get("avg_volume")
                            )
                        elif field == "rsi":
                            field_value = row.get("rsi") or row.get("RSI")
                        elif field == "macd":
                            field_value = row.get("macd") or row.get("MACD")
                        elif field == "tsi":
                            field_value = row.get("tsi") or row.get("TSI")

                        if field_value is None or not evaluate_condition(
                            field_value, operator, threshold
                        ):
                            passes_all = False
                            break
                    if passes_all:
                        filtered_results.append(row)
                results = (
                    pd.DataFrame(filtered_results)
                    if filtered_results
                    else pd.DataFrame()
                )
                # Simplified status print
                ops_str = " and ".join([f"{op} {val}" for op, val in ops_list])
                print(f"Filtering {field} ({ops_str})...\n")

        # Apply name filter if specified
        if name_filter and not results.empty:
            print(f"Filtering for name containing: '{name_filter}'...")

            # Load etfs.json to get friendly names
            etfs_file = Path("config/etfs.json")
            if not etfs_file.exists():
                etfs_file = Path(data_dir) / "etfs.json"

            if etfs_file.exists():
                with open(etfs_file) as f:  # type: ignore[assignment]
                    etfs_lookup = json.load(f)  # type: ignore[arg-type]

                filtered_by_name = []
                # Support SQL-style % wildcard by converting to regex
                raw_pattern = name_filter.lower()
                # Default behavior: wrap in % if no wildcards provided
                if "%" not in raw_pattern:
                    raw_pattern = f"%{raw_pattern}%"

                # IMPORTANT: Convert SQL wildcard % to regex .*
                # and handle literal dots in tickers
                # On some Python versions/OSs, re.escape might NOT escape '%'
                regex_pattern = (
                    re.escape(raw_pattern).replace(r"\%", ".*").replace("%", ".*")
                )

                # Check BOTH 'ticker' and 'ticker.lower()' to be safe
                for _, row in results.iterrows():
                    ticker_raw = str(row["ticker"])
                    ticker_low = ticker_raw.lower()

                    # Look up name from etfs_lookup (handling the dict structure)
                    # Use ticker_raw first, then case-insensitive lookup
                    etf_info = etfs_lookup.get(ticker_raw)
                    if not etf_info:
                        # Case-insensitive lookup (tickers in JSON might be inconsistent)
                        for k, v in etfs_lookup.items():
                            if k.lower() == ticker_low:
                                etf_info = v
                                break

                    name = ""
                    if isinstance(etf_info, dict):
                        name = etf_info.get("name", "").lower()

                    # Match against name, full ticker (DTE.DE), or ticker prefix (DTE)
                    ticker_prefix = ticker_low.split(".")[0]

                    if (
                        (name and re.fullmatch(regex_pattern, name))
                        or re.fullmatch(regex_pattern, ticker_low)
                        or re.fullmatch(regex_pattern, ticker_prefix)
                    ):
                        filtered_by_name.append(row)

                results = (
                    pd.DataFrame(filtered_by_name)
                    if filtered_by_name
                    else pd.DataFrame()
                )

        # Apply custom DSL strategy if specified
        if strategy_path and not results.empty:
            print(f"Applying custom strategy: {strategy_path}...")
            strat_file = Path(strategy_path)
            if not strat_file.exists():
                print(f"[ERROR] Strategy file not found: {strategy_path}")
            else:
                with open(strat_file, "r") as f:  # type: ignore[assignment]
                    content = f.read()  # type: ignore[attr-defined]

                entry_script, exit_script = parse_strategy_scripts(content)

                filtered_results = []
                bt = Backtester(db_path=db.db_path)

                # Header for live discovery
                if not quiet:
                    print(f"\n[STRATEGY] Discovering matches for: {strategy_path}")
                    print(
                        f"{'TICKER':<12} | {'MATCH':<5} | {'PRICE':<8} | {'EMA 50':<8}"
                    )
                    print("-" * 45)

                for _, row in tqdm(
                    results.iterrows(),
                    total=len(results),
                    desc="Executing Strategy",
                    leave=False,
                ):
                    ticker = row["ticker"]
                    try:
                        df = db.get_ticker_data(ticker, days=253)
                        if df.empty or len(df) < 50:
                            continue

                        res = bt.scripted_strategy(
                            df,
                            ticker,
                            entry_script=entry_script,
                            exit_script=exit_script,
                            manager=manager,
                        )

                        # Check last signal
                        if res["df"]["signal"].iloc[-1] == 1:
                            filtered_results.append(row)
                            if not quiet:
                                # Live reporting of matches
                                last_row = df.iloc[-1]
                                price = last_row.get("Close", 0.0)
                                ema = last_row.get("EMA_50", 0.0)
                                print(
                                    f"{ticker:<12} | \033[92mYES\033[0m   | {price:>8.2f} | {ema:>8.2f}"
                                )
                    except Exception:
                        continue

                if not quiet:
                    print("-" * 45 + "\n")

                results = (
                    pd.DataFrame(filtered_results)
                    if filtered_results
                    else pd.DataFrame()
                )

        screener.print_results(results, format_name=format_name)

        if results.empty:
            print("\n[WARNING] No tickers matched the criteria.")
        elif plot_results:
            if clean_plots and Path(plot_dir).exists():
                print(f"Cleaning plots directory: {plot_dir}...")
                for f in Path(plot_dir).glob("*"):
                    if (
                        f.name not in ["index.html", "plot_manifest.json"]
                        and f.is_file()
                    ):
                        f.unlink()

            # Combined progress message
            storage = ParquetStorage(data_dir=data_dir)
            plotter = InteractivePlotter(output_dir=plot_dir)

            for _, row in tqdm(
                results.iterrows(),
                total=len(results),
                desc="Generating Plots",
                leave=True,
            ):
                ticker = row["ticker"]
                df = storage.load_etf_data(ticker)
                if not df.empty:
                    df = add_indicators(df)
                    plotter.plot_etf_analysis(df, ticker)
            print(f"Done. Plots saved to '{plot_dir}/'")

        db.close()

    except Exception as e:

        print(f"Error: {str(e)}", file=sys.stderr)

        sys.exit(1)


def discover_etfs(
    tickers: Optional[list[str]] = None,
    etfs_file: str = "config/etfs.json",
    blacklist_file: str = "config/blacklist.json",
) -> None:
    """

    Discover and validate ETF tickers on Yahoo Finance.



    Args:

        tickers: List of tickers to validate. If None, uses predefined list.

        etfs_file: JSON file to save working ETFs

        blacklist_file: JSON file to save blacklisted ETFs

    """

    try:

        discovery = ETFDiscovery(etfs_file=etfs_file, blacklist_file=blacklist_file)

        results = discovery.discover(tickers=tickers, verbose=True)

        print("\n[DATA] Discovery Summary:")

        print(f"  Working: {len(results['working'])} ETFs")

        print(f"  Blacklisted: {len(results['blacklisted'])} ETFs")

        if results["working"]:

            print("\n[OK] Working ETFs:")

            for ticker in sorted(results["working"].keys()):

                print(f"  - {ticker}")

        if results["blacklisted"]:

            print("\n[X] Blacklisted ETFs:")

            for ticker in sorted(results["blacklisted"].keys()):

                print(f"  - {ticker}")

    except Exception as e:

        print(f"Error: {str(e)}", file=sys.stderr)

        sys.exit(1)


def extract_xetra_etfs(
    csv_file: str = "reference/t7-xetr-allTradableInstruments.csv",
    etfs_file: str = "config/etfs.json",
    blacklist_file: str = "config/blacklist.json",
) -> None:
    """

    Extract and validate XETRA ETF tickers from Deutsche Brse CSV.



    Args:

        csv_file: Path to Deutsche Brse CSV file

        etfs_file: JSON file to save working ETFs

        blacklist_file: JSON file to save blacklisted ETFs

    """

    try:

        extractor = XETRETFExtractor(
            csv_file=csv_file,
            etfs_file=etfs_file,
            blacklist_file=blacklist_file,
        )

        results = extractor.discover_and_validate(verbose=True)

        print("\n[DATA] Extraction Summary:")

        print(f"  CSV File: {csv_file}")

        print(f"  Working: {len(results['working'])} ETFs")

        print(f"  Blacklisted: {len(results['blacklisted'])} ETFs")

        if results["working"]:

            print("\n[OK] Top 20 Working ETFs:")

            for ticker in sorted(results["working"].keys())[:20]:

                print(f"  - {ticker}")

            if len(results["working"]) > 20:

                print(f"  ... and {len(results['working']) - 20} more")

    except Exception as e:

        print(f"Error: {str(e)}", file=sys.stderr)

        sys.exit(1)


def discover_all_etfs(
    etfs_file: str = "config/etfs.json",
    blacklist_file: str = "config/blacklist.json",
    max_workers: int = 5,
) -> None:
    """

    Discover ALL XETRA ETFs from justETFs and validate in parallel.



    Args:

        etfs_file: JSON file to save working ETFs

        blacklist_file: JSON file to save blacklisted ETFs

        max_workers: Number of parallel validation workers

    """

    try:

        discovery = ETFDiscovery(etfs_file=etfs_file, blacklist_file=blacklist_file)

        print("[START] Starting full XETRA ETF discovery from justETFs...\n")

        results = discovery.discover_parallel(
            tickers=None, max_workers=max_workers, verbose=True
        )

        print("\n[DATA] Discovery Complete!")

        print(f"  [OK] Working: {len(results['working'])} ETFs")

        print(f"  [X] Blacklisted: {len(results['blacklisted'])} ETFs")

        print("\n  Saved to:")

        print(f"    - {etfs_file} (use for screener)")

        print(f"    - {blacklist_file} (review delisted)")

    except Exception as e:

        print(f"Error: {str(e)}", file=sys.stderr)

        sys.exit(1)


def refresh_database(
    depth: int = 365,
    csv_file: str = "reference/t7-xetr-allTradableInstruments.csv",
    etfs_file: str = "config/etfs.json",
    blacklist_file: str = "config/blacklist.json",
    force: bool = False,
    include_blacklist: bool = False,
) -> None:
    """

    Refresh SQLite database by fetching/extending data for tickers from CSV.



    Incrementally fills gaps in historical data. Only fetches what's missing.



    Args:

        depth: Target number of days to maintain, counting back from today (e.g., 365 = today back 365 days)

        csv_file: Path to Deutsche Brse CSV file

        etfs_file: JSON file with validated ETFs

        blacklist_file: JSON file with blacklisted ETFs

        force: Re-fetch all tickers even if cached (default: False)

        include_blacklist: Include blacklisted tickers (default: False)

    """

    try:

        print(f" Starting database refresh (depth: {depth} days)...\n")

        # Extract tickers from CSV

        print(f"[READ] Reading ETF tickers from {csv_file}...")

        extractor = XETRETFExtractor(
            csv_file=csv_file,
            etfs_file=etfs_file,
            blacklist_file=blacklist_file,
        )

        tickers = extractor.extract_etf_tickers()

        if not tickers and extractor.working_etfs:
            print(
                "[WARN] CSV ticker list was empty; using validated tickers from config/etfs.json."
            )
            tickers = dict(extractor.working_etfs)

        if not tickers:
            print("[ERROR] No tickers available for refresh. Exiting.")
            return

        # Load blacklist and promote any long-lived missing symbols first.
        tracker = DelistingTracker(blacklist_file=blacklist_file)
        promoted = tracker.promote_aged_missing(threshold_days=14)
        if promoted:
            print(
                f"[INFO] Promoted {len(promoted)} missing tickers to blacklist after 14 days of non-existence."
            )
        raw_blacklist = tracker.load_blacklist()
        extractor.blacklist = dict(raw_blacklist)
        blacklist = {str(k).upper(): v for k, v in raw_blacklist.items()}

        # Filter out blacklisted tickers (unless --include-blacklist)
        if not include_blacklist:
            original_count = len(tickers)
            tickers = [t for t in tickers if t.upper() not in blacklist]  # type: ignore[assignment]
            filtered_count = original_count - len(tickers)
            print(
                f"[OK] Found {len(tickers)} tickers in CSV (filtered out {filtered_count} blacklisted)\n"
            )
        else:
            print(f"[OK] Found {len(tickers)} tickers in CSV (including blacklisted)\n")

        # Initialize database
        db = MarketDatabase()

        fetcher = create_market_data_provider()

        # Fetch and store data

        print(f"[DATA] Processing {len(tickers)} ETFs (target {depth} days)...\n")

        successful = 0

        failed = 0

        skipped = 0

        updated = 0

        pbar = tqdm(tickers, desc="Processing", ncols=80)
        for ticker in pbar:
            pbar.set_description(f"Processing | {ticker}")
            try:
                # Determine action
                ticker_exists = db.ticker_exists(ticker)

                if force:
                    # Force: re-fetch everything
                    action = "refetch"
                elif not ticker_exists:
                    # New: fetch from scratch
                    action = "new"
                else:
                    # Existing: check if we need to extend depth
                    oldest_date = db.get_oldest_date(ticker)
                    if oldest_date:
                        from datetime import datetime, date

                        try:
                            # Standardize to naive dates for comparison
                            # Some datasets might have timestamps 'YYYY-MM-DD HH:MM:SS'
                            oldest_dt = datetime.strptime(
                                oldest_date.split(" ")[0], "%Y-%m-%d"
                            ).date()
                            today_dt = date.today()
                            days_in_db = (today_dt - oldest_dt).days

                            if days_in_db < depth:
                                # Check if it's already "maxed out" in the blacklist
                                if (
                                    ticker.upper() in blacklist
                                    and blacklist[ticker.upper()].get("reason")
                                    == "Max depth reached"
                                ):
                                    action = "skip"
                                else:
                                    action = "extend"
                            else:
                                action = "skip"
                        except (ValueError, TypeError) as e:
                            pbar.write(
                                f"[WARN] Error parsing date '{oldest_date}' for {ticker}: {e}"
                            )
                            action = "refetch"

                    else:
                        action = "new"

                if action == "skip":
                    skipped += 1
                    continue

                if action == "extend":
                    pbar.write(
                        f"DEBUG: {ticker} has {days_in_db} days, need {depth} (Oldest: {oldest_date})"
                    )

                # Fetch data
                try:
                    df = fetcher.fetch_historical_data(ticker, days=depth)
                except ValueError as e:
                    if "No data found for symbol" in str(e):
                        pbar.write(f"[ERROR] No data found for {ticker}")
                        tracker.mark_missing(
                            ticker, reason="No data found during refresh"
                        )
                        promoted = tracker.promote_aged_missing(threshold_days=14)
                        if ticker.upper() in promoted:
                            pbar.write(
                                f"[INFO] {ticker} has been missing for 14+ days and was promoted to blacklist."
                            )
                        failed += 1
                        continue
                    else:
                        raise e

                if df is None or df.empty:
                    pbar.write(f"[ERROR] No data found for {ticker}")
                    tracker.mark_missing(ticker, reason="No data found during refresh")
                    promoted = tracker.promote_aged_missing(threshold_days=14)
                    if ticker.upper() in promoted:
                        pbar.write(
                            f"[INFO] {ticker} has been missing for 14+ days and was promoted to blacklist."
                        )
                    failed += 1
                    continue

                # Check for stale data that may indicate a delisted symbol.
                from datetime import date

                latest_date = df["Date"].max().date()
                if (date.today() - latest_date).days > 14:
                    pbar.write(
                        f"[WARN] {ticker} data is stale (Latest date: {latest_date}). Promoting to blacklist if it remains stale."
                    )
                    tracker.mark_missing(ticker, reason="Stale data (likely delisted)")
                    promoted = tracker.promote_aged_missing(threshold_days=14)
                    if ticker.upper() in promoted:
                        pbar.write(
                            f"[INFO] {ticker} stale data exceeded 14 days and was promoted to blacklist."
                        )
                    skipped += 1
                    continue

                if action == "extend":
                    # Check if the oldest date moved
                    new_oldest_dt = df["Date"].min().date() if not df.empty else None
                    if new_oldest_dt and new_oldest_dt >= oldest_dt:
                        pbar.write(
                            f"[INFO] {ticker} already at max available depth ({days_in_db} days)."
                        )
                        # Reaching the provider's oldest available candle does not
                        # make an otherwise live symbol invalid. Keep it eligible
                        # for incremental refreshes and screening.
                        skipped += 1
                        continue

                # Add indicators

                df = add_indicators(df)

                # Store in database (INSERT OR REPLACE handles updates)

                db.insert_dataframe(df, ticker)

                if action == "new":

                    successful += 1

                elif action == "extend":

                    updated += 1

                else:  # refetch

                    successful += 1

            except Exception as e:
                pbar.write(f"[PANIC] Unexpected error processing {ticker}: {str(e)}")
                failed += 1

        db.close()

        # Print summary

        print("\n[OK] Database refresh complete!")

        print(f"  [OK] New: {successful}")

        print(f"   Extended: {updated}")

        print(f"   Skipped: {skipped}")

        print(f"  [X] Failed: {failed}")

        print(f"   Skipped: {skipped}")

        print(f"   Total: {successful + updated + failed + skipped}/{len(tickers)}")

    except Exception as e:

        print(f"Error: {str(e)}", file=sys.stderr)

        sys.exit(1)


def main() -> None:
    """Main CLI entry point."""

    parser = argparse.ArgumentParser(
        prog="stock-screener",
        description="Stock Screener - Swing trading analysis for Nasdaq, Stockholm, and Xetra listings",
        epilog="""

======================== QUICK START GUIDE ========================



[START] FIRST TIME SETUP:

   1. Extract ETF list:          stock-screener extract

   2. Refresh database:           stock-screener refresh --depth 365

   3. Screen for opportunities:   stock-screener screener --aVol 50K --days 10 --swing



[DAILY] DAILY WORKFLOW:

   * Quick refresh:               stock-screener refresh --depth 30

   * Find swing setups:           stock-screener screener --swing --aVol 50K

   * Check uptrends:              stock-screener screener --supt green --aVol 50K



[FIND] DISCOVERY:

   * Validate specific ETFs:      stock-screener discover EXS1.DE EUNG.DE

   * Discover all (5-10 min):     stock-screener discover-all --workers 5



[DATA] SCREENING EXAMPLES:

   * Screen by volume:            stock-screener screener --aVol 100K --days 10

   * Swing-ready setups:          stock-screener screener --swing --swing-pull 2.0 --aVol 50K

   * Weekly trends (GREEN):       stock-screener screener --supt green --timeframe 1W --aVol 100K

   * Reversal candidates (RED):   stock-screener screener --supt red --red-streak 10 --aVol 50K



[SAVE] DATA MANAGEMENT:

   * Fetch specific ETFs:         stock-screener fetch EXS1.DE EUNG.DE --days 365

   * List cached data:            stock-screener list

   * Database rebuild:            stock-screener refresh --depth 365 --force



[VIEW] OUTPUT FORMATS:

   * Compact (volume only):       stock-screener screener --format compact

   * Default (indicators):        stock-screener screener --format default

   * Detailed (full data):        stock-screener screener --format detailed



[HELP] For detailed help on a command: stock-screener <command> --help



====================================================================

        """,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # Fetch command

    fetch_parser = subparsers.add_parser(
        "fetch",
        help="Fetch & analyze market data: parquet + plots",
        description="Download historical data, calculate indicators, save data & generate charts",
    )

    fetch_parser.add_argument(
        "symbols",
        nargs="+",
        help="Ticker symbols to fetch (e.g., EXS1.DE EUNG.DE)",
    )

    fetch_parser.add_argument(
        "--days",
        type=int,
        default=365,
        help="Number of days of historical data (default: 365)",
    )

    fetch_parser.add_argument(
        "--interval",
        choices=["1d", "4h"],
        default="1d",
        help="Yahoo Finance candle interval (default: 1d)",
    )

    fetch_parser.add_argument(
        "--source",
        choices=["yfinance", "finnhub"],
        default="yfinance",
        help="Data source (default: yfinance)",
    )

    fetch_parser.add_argument(
        "--api-key",
        help="Finnhub API key (only for --source finnhub)",
    )

    fetch_parser.add_argument(
        "--data-dir",
        default="data",
        help="Directory to store parquet files (default: data)",
    )

    fetch_parser.add_argument(
        "--plot",
        action="store_true",
        help="Generate analysis plots for fetched tickers",
    )

    fetch_parser.add_argument(
        "--plot-dir",
        default="plots",
        help="Directory to store plots (default: plots)",
    )

    fetch_parser.add_argument(
        "--plot-format",
        choices=["html"],
        default="html",
        help="Format for analysis plots (default: html)",
    )

    fetch_parser.add_argument(
        "--no-plot-clean",
        action="store_false",
        dest="plot_clean",
        help="Do NOT wipe the plot directory before generating new ones",
    )
    fetch_parser.set_defaults(plot_clean=True)

    fetch_parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress all output except the progress bar",
    )

    # List command

    list_parser = subparsers.add_parser(
        "list",
        help="View cached market data",
        description="Show all tickers in database with data range",
    )

    list_parser.add_argument(
        "--data-dir",
        default="data",
        help="Directory containing parquet files (default: data)",
    )

    # Screener command

    screener_parser = subparsers.add_parser(
        "screener",
        help="Find tickers matching criteria: volume, trends, signals",
        description="Screen cached market data by volume, technical indicators, and trend patterns",
    )

    screener_parser.add_argument(
        "symbols",
        nargs="*",
        help="Ticker symbols to screen (e.g., EXS1.DE EUNG.DE). If empty, screens all in database.",
    )

    screener_parser.add_argument(
        "--nofEtfs",
        type=int,
        default=None,
        help="Number of top tickers to return (default from output_formats.json config, or 10)",
    )

    screener_parser.add_argument(
        "--aVol",
        type=parse_volume,
        default=0,
        help="Minimum average volume (default: 0). Use K for thousands, M for millions (e.g., 100K, 1.5M)",
    )

    screener_parser.add_argument(
        "--days",
        type=int,
        default=5,
        help="Number of days to analyze (default: 5)",
    )

    screener_parser.add_argument(
        "--keep-days",
        type=int,
        default=365,
        help="Keep data for this many days; prune older (default: 365)",
    )

    screener_parser.add_argument(
        "--api-key",
        help="Finnhub API key (or set FINNHUB_API_KEY env var)",
    )
    screener_parser.add_argument(
        "--strategy",
        help="Path to DSL strategy file (e.g. strategies/loose_trend.dsl)",
    )
    screener_parser.add_argument(
        "--format",
        choices=["default", "compact", "detailed"],
        default="default",
        help="Output format template (default: default)",
    )

    screener_parser.add_argument(
        "--compact",
        action="store_true",
        help="Use compact output format (shorthand for --format compact)",
    )

    screener_parser.add_argument(
        "--detailed",
        action="store_true",
        help="Use detailed output format (shorthand for --format detailed)",
    )

    screener_parser.add_argument(
        "--default",
        action="store_true",
        help="Use default output format (shorthand for --format default)",
    )

    screener_parser.add_argument(
        "--swing",
        action="store_true",
        help="Filter for swing-ready setups (price dipped to EMA50 in uptrend)",
    )

    screener_parser.add_argument(
        "--swing-pull",
        type=float,
        default=2.0,
        help="Minimum pullback %% from recent high for swing filter (default: 2.0)",
    )

    screener_parser.add_argument(
        "--supt",
        choices=["green", "red"],
        help="Filter by Supertrend color (green: price > supertrend, red: price < supertrend)",
    )

    screener_parser.add_argument(
        "--data-dir",
        default="data",
        help="Directory containing etfs.json (default: data)",
    )

    screener_parser.add_argument(
        "--timeframe",
        choices=["1D", "1W"],
        default="1D",
        help="Timeframe for Supertrend calculation ('1D' daily or '1W' weekly, default: 1D)",
    )

    screener_parser.add_argument(
        "--st-period",
        type=int,
        default=10,
        help="Supertrend ATR period (default: 10)",
    )

    screener_parser.add_argument(
        "--st-multiplier",
        type=float,
        default=3.0,
        help="Supertrend multiplier (default: 3.0, try 2.0-3.5 to adjust sensitivity)",
    )

    screener_parser.add_argument(
        "--red-streak",
        type=int,
        default=0,
        help="Minimum consecutive RED days for reversal candidates (0 = all, 10+ = strong signal, use with --supt red)",
    )

    screener_parser.add_argument(
        "--name",
        type=str,
        default=None,
        help="Filter instruments by name (case-insensitive substring match)",
    )

    screener_parser.add_argument(
        "--plot",
        action="store_true",
        help="Generate plots for matching tickers",
    )

    screener_parser.add_argument(
        "--plot-dir",
        type=str,
        default="plots",
        help="Directory to save plots (default: plots)",
    )

    screener_parser.add_argument(
        "--plot-format",
        choices=["html"],
        default="html",
        help="Format for plots (default: html)",
    )

    screener_parser.add_argument(
        "--no-plot-clean",
        action="store_false",
        dest="plot_clean",
        help="Do NOT wipe the plot directory before generating new ones",
    )
    screener_parser.set_defaults(plot_clean=True)

    screener_parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress all output except matches",
    )

    # Conditional operators: close, ema, pullback, volume, rsi, macd, tsi
    for field in ["close", "ema", "pullback", "volume", "rsi", "macd", "tsi"]:
        # Choose type based on field
        data_type = float
        if field == "volume":
            data_type = parse_volume  # type: ignore[assignment]

        for op in ["gt", "gte", "lt", "lte", "eq", "ne"]:
            arg_name = f"--{field}-{op}"
            screener_parser.add_argument(
                arg_name,
                type=data_type,
                help=f"Filter {field} {op} value (e.g., --{field}-{op} 50)",
            )

    # Discover command

    discover_parser = subparsers.add_parser(
        "discover",
        help="Validate ETF tickers: test if they trade",
        description="Check if ETF tickers are valid and tradeable on XETRA",
    )

    discover_parser.add_argument(
        "symbols",
        nargs="*",
        help="ETF symbols to validate. If empty, validates predefined XETRA list.",
    )

    discover_parser.add_argument(
        "--etfs-file",
        default="config/etfs.json",
        help="JSON file to save validated ETFs (default: config/etfs.json)",
    )

    discover_parser.add_argument(
        "--blacklist-file",
        default="config/blacklist.json",
        help="JSON file to save blacklisted/invalid ETFs (default: config/blacklist.json)",
    )

    # Discover all command

    discover_all_parser = subparsers.add_parser(
        "discover-all",
        help="Find all ~3000 XETRA ETFs (5-10 min)",
        description="Comprehensive discovery of all XETRA ETFs from justETFs database",
    )

    discover_all_parser.add_argument(
        "--etfs-file",
        default="config/etfs.json",
        help="JSON file to save validated ETFs (default: config/etfs.json)",
    )

    discover_all_parser.add_argument(
        "--blacklist-file",
        default="config/blacklist.json",
        help="JSON file to save blacklisted/invalid ETFs (default: config/blacklist.json)",
    )

    discover_all_parser.add_argument(
        "--workers",
        type=int,
        default=5,
        help="Number of parallel workers (default: 5, use 1-10)",
    )

    # Refresh command

    refresh_parser = subparsers.add_parser(
        "refresh",
        help="Update database: fetch missing historical data",
        description="Incrementally fill database with historical data for all XETRA ETFs",
    )

    refresh_parser.add_argument(
        "--depth",
        type=int,
        default=365,
        help="Target number of days of historical data (default: 365). Extends existing data to reach this depth.",
    )

    refresh_parser.add_argument(
        "--csv-file",
        default="reference/t7-xetr-allTradableInstruments.csv",
        help="Path to Deutsche Brse CSV file (default: reference/t7-xetr-allTradableInstruments.csv)",
    )

    refresh_parser.add_argument(
        "--etfs-file",
        default="config/etfs.json",
        help="JSON file with validated ETFs (default: config/etfs.json)",
    )

    refresh_parser.add_argument(
        "--blacklist-file",
        default="config/blacklist.json",
        help="JSON file with blacklisted ETFs (default: config/blacklist.json)",
    )

    refresh_parser.add_argument(
        "--force",
        action="store_true",
        help="Re-fetch all tickers even if already cached (full refresh)",
    )

    refresh_parser.add_argument(
        "--include-blacklist",
        action="store_true",
        help="Include blacklisted tickers (useful for re-validation)",
    )

    # Extract command

    extract_parser = subparsers.add_parser(
        "extract",
        help="Parse Deutsche Brse CSV: validate ETF list",
        description="Extract and validate XETRA ETF tickers from official CSV file",
    )

    extract_parser.add_argument(
        "--csv-file",
        default="reference/t7-xetr-allTradableInstruments.csv",
        help="Path to Deutsche Brse CSV file",
    )

    extract_parser.add_argument(
        "--etfs-file",
        default="config/etfs.json",
        help="JSON file to save validated ETFs (default: config/etfs.json)",
    )

    extract_parser.add_argument(
        "--blacklist-file",
        default="config/blacklist.json",
        help="JSON file to save blacklisted/invalid ETFs (default: config/blacklist.json)",
    )

    # Hotlist command

    hotlist_parser = subparsers.add_parser(
        "hotlist",
        help="Generate swing trading hotlist (daily prospects)",
        description="Create a timestamped report of ETFs with green supertrend and swing setups",
    )

    hotlist_parser.add_argument(
        "--aVol",
        type=parse_volume,
        default=10_000_000,
        help="Minimum average volume (default: 10M). Use K for thousands, M for millions (e.g., 100K, 1.5M)",
    )

    hotlist_parser.add_argument(
        "--days",
        type=int,
        default=10,
        help="Number of days to analyze (default: 10)",
    )

    hotlist_parser.add_argument(
        "--output",
        default="logs",
        help="Directory to save hotlist report (default: logs)",
    )

    hotlist_parser.add_argument(
        "--swing-pull",
        type=float,
        default=2.0,
        help="Minimum pullback %% from recent high (default: 2.0)",
    )

    hotlist_parser.add_argument(
        "--ema-distance",
        type=float,
        default=5.0,
        help="Maximum distance %% from EMA50 (default: 5.0)",
    )

    hotlist_parser.add_argument(
        "--timeframe",
        choices=["1D", "1W"],
        default="1D",
        help="Timeframe for analysis ('1D' daily or '1W' weekly, default: 1D)",
    )

    hotlist_parser.add_argument(
        "--st-period",
        type=int,
        default=10,
        help="Supertrend ATR period (default: 10)",
    )

    hotlist_parser.add_argument(
        "--st-multiplier",
        type=float,
        default=3.0,
        help="Supertrend multiplier (default: 3.0)",
    )

    query_parser = subparsers.add_parser(
        "query",
        help="Run structured queries over Parquet history and cached artifacts",
        description="Explore stored market data through a stable query service shared by the CLI and dashboard.",
    )
    query_parser.add_argument(
        "--dataset",
        choices=["signal_scan", "price_history", "shortlist"],
        default="signal_scan",
        help="Named dataset to query (default: signal_scan)",
    )
    query_parser.add_argument(
        "--source",
        choices=["xetra", "nasdaq", "sweden", "list", "all_lists"],
        default="xetra",
        help="Universe source for signal_scan queries (default: xetra)",
    )
    query_parser.add_argument(
        "--signal",
        choices=[
            "trend_forming",
            "elusive_dip",
            "downtrend_turnaround",
            "trend_weakening",
        ],
        default="trend_forming",
        help="Named signal preset for signal_scan (default: trend_forming)",
    )
    query_parser.add_argument(
        "--min-reliability",
        type=float,
        default=6.0,
        help="Minimum reliability score for signal_scan matches (default: 6.0)",
    )
    query_parser.add_argument(
        "--signal-age-max",
        type=int,
        default=5,
        help="Maximum bars since the signal trigger for signal_scan matches (default: 5)",
    )
    query_parser.add_argument(
        "--ticker",
        help="Ticker symbol for price_history queries (e.g. EXS1.DE)",
    )
    query_parser.add_argument(
        "--label",
        choices=["All", "Buy", "Watch", "Skip"],
        default="All",
        help="Shortlist label filter (default: All)",
    )
    query_parser.add_argument(
        "--days",
        type=int,
        default=90,
        help="Trailing trading rows for price_history when no explicit date range is provided (default: 90)",
    )
    query_parser.add_argument(
        "--start-date",
        help="Inclusive start date for price_history queries (YYYY-MM-DD)",
    )
    query_parser.add_argument(
        "--end-date",
        help="Inclusive end date for price_history queries (YYYY-MM-DD)",
    )
    query_parser.add_argument(
        "--columns",
        help="Comma-separated column list, or * for all columns",
    )
    query_parser.add_argument(
        "--limit",
        type=int,
        default=120,
        help="Maximum preview rows to return (default: 120)",
    )
    query_parser.add_argument(
        "--sort-by",
        default="final_score",
        help="Sort key for shortlist queries (default: final_score)",
    )
    query_parser.add_argument(
        "--output-format",
        choices=["table", "json", "csv"],
        default="table",
        help="Render format for CLI output (default: table)",
    )
    query_parser.add_argument(
        "--output-path",
        help="Optional file path to write the rendered result",
    )

    args = parser.parse_args()

    if args.command == "fetch":

        fetch_and_analyze(
            args.symbols,
            days=args.days,
            interval=args.interval,
            api_key=args.api_key,
            data_dir=args.data_dir,
            plot_dir=args.plot_dir,
            source=args.source,
            plot_format=args.plot_format,
            quiet=args.quiet,
            clean_plots=args.plot_clean,
            plot_results=args.plot,
        )

    elif args.command == "list":

        list_saved_etfs(data_dir=args.data_dir)

    elif args.command == "screener":

        # Determine format from convenience flags or --format argument

        format_name = args.format

        if args.compact:

            format_name = "compact"

        elif args.detailed:

            format_name = "detailed"

        elif args.default:

            format_name = "default"

        elif args.swing:

            format_name = "swing"

        # Extract conditional filters from args
        conditions = {}
        min_avg_volume = args.aVol
        for field in ["close", "ema", "pullback", "volume", "rsi", "macd", "tsi"]:
            field_conditions = []
            for op in ["gt", "gte", "lt", "lte", "eq", "ne"]:

                attr_name = f"{field}_{op}" if field != "pullback" else f"pb_{op}"

                if hasattr(args, attr_name) and getattr(args, attr_name) is not None:

                    val = getattr(args, attr_name)

                    field_conditions.append((op, val))

                    # If volume condition is provided, use it to update min_avg_volume

                    if field == "volume" and op in ["gt", "gte"]:

                        min_avg_volume = min(min_avg_volume, val)

            if field_conditions:

                conditions[field] = field_conditions

        screen_etfs(
            symbols=args.symbols if args.symbols else None,
            nof_etfs=args.nofEtfs,
            min_avg_volume=min_avg_volume,
            days=args.days,
            days_to_keep=args.keep_days,
            api_key=args.api_key,
            strategy_path=args.strategy,
            format_name=format_name,
            data_dir=args.data_dir,
            filter_swing=args.swing,
            swing_pullback=args.swing_pull,
            supertrend_filter=args.supt,
            timeframe=args.timeframe,
            st_period=args.st_period,
            st_multiplier=args.st_multiplier,
            red_streak_min=args.red_streak,
            conditions=conditions if conditions else None,
            name_filter=args.name,
            plot_results=args.plot,
            plot_dir=args.plot_dir,
            plot_format=args.plot_format,
            clean_plots=args.plot_clean,
            quiet=args.quiet,
        )

    elif args.command == "discover":

        discover_etfs(
            tickers=args.symbols if args.symbols else None,
            etfs_file=args.etfs_file,
            blacklist_file=args.blacklist_file,
        )

    elif args.command == "discover-all":

        discover_all_etfs(
            etfs_file=args.etfs_file,
            blacklist_file=args.blacklist_file,
            max_workers=args.workers,
        )

    elif args.command == "refresh":

        refresh_database(
            depth=args.depth,
            csv_file=args.csv_file,
            etfs_file=args.etfs_file,
            blacklist_file=args.blacklist_file,
            force=args.force,
            include_blacklist=args.include_blacklist,
        )

    elif args.command == "extract":

        extract_xetra_etfs(
            csv_file=args.csv_file,
            etfs_file=args.etfs_file,
            blacklist_file=args.blacklist_file,
        )

    elif args.command == "hotlist":

        generate_hotlist(
            min_avg_volume=args.aVol,
            days=args.days,
            output_dir=args.output,
            min_pullback=args.swing_pull,
            max_distance_from_ema=args.ema_distance,
            st_period=args.st_period,
            st_multiplier=args.st_multiplier,
            timeframe=args.timeframe,
        )

    elif args.command == "query":

        run_query_cli(
            dataset=args.dataset,
            ticker=args.ticker,
            source=args.source,
            signal=args.signal,
            min_reliability=args.min_reliability,
            signal_age_max=args.signal_age_max,
            label=args.label,
            days=args.days,
            start_date=args.start_date,
            end_date=args.end_date,
            columns=args.columns,
            limit=args.limit,
            sort_by=args.sort_by,
            output_format=args.output_format,
            output_path=args.output_path,
        )

    else:

        parser.print_help()


if __name__ == "__main__":

    main()
