"""Stock Screener for volume-based filtering."""

import json
import re
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from ETF_screener.data_fetcher import FinnhubFetcher
from ETF_screener.database import MarketDatabase
from ETF_screener.indicators import add_indicators, calculate_ema, calculate_supertrend
from ETF_screener.strategy_manager import CachedStrategyManager

# ANSI color codes
GREEN = "\033[92m"
RED = "\033[91m"
RESET = "\033[0m"


class StockScreener:
    """Screen and filter ETFs based on technical criteria."""

    def __init__(self, db: Optional[MarketDatabase] = None, api_key: Optional[str] = None):
        """
        Initialize screener.

        Args:
            db: Database instance
            api_key: Finnhub API key (optional)
        """
        self.db = db or MarketDatabase()
        self.manager = CachedStrategyManager(self.db)
        self.fetcher = FinnhubFetcher(api_key=api_key) if api_key else None
        self.formats = self._load_formats()

    def screen_by_volume(
        self,
        min_days: int = 10,
        min_avg_volume: int = 10_000_000,
        max_results: Optional[int] = None,
        fetch_missing: bool = True,
    ) -> pd.DataFrame:
        """
        Screen ETFs by average volume in last N days.

        Args:
            min_days: Number of days to look back
            min_avg_volume: Minimum average volume threshold
            max_results: Limit results (top by volume)
            fetch_missing: Fetch missing market data from Finnhub

        Returns:
            DataFrame with screened ETFs
        """
        # Get candidates from database
        results = self.db.query_by_volume(
            min_days=min_days, min_volume=min_avg_volume, limit=None
        )

        if results.empty:
            return pd.DataFrame()

        # If fetch_missing enabled and no results, try fetching some popular ETFs
        if results.empty and fetch_missing:
            print(
                f"No ETFs found with avg volume >= {min_avg_volume:,}. "
                "Consider fetching more data with: stock-screener fetch <TICKER>"
            )
            return pd.DataFrame()

        # Limit results if specified
        if max_results:
            results = results.head(max_results)

        return results

    def filter_swing_setups(
        self,
        results: pd.DataFrame,
        db: Optional["MarketDatabase"] = None,
        min_pullback: float = 2.0,
        max_distance_from_ema: float = 5.0,
        require_green_supertrend: bool = True,
        st_period: int = 10,
        st_multiplier: float = 3.0,
        timeframe: str = "1D",
    ) -> pd.DataFrame:
        """
        Filter for swing-ready setups: price dipped towards EMA50 but in uptrend.

        Calculates swing metrics from full historical data for each ticker.

        Args:
            results: DataFrame from screen_by_volume
            db: Database instance to fetch historical data
            min_pullback: Minimum pullback % from recent high
            max_distance_from_ema: Maximum distance % from EMA50 (small dip)
            require_green_supertrend: Only include if price > supertrend (GREEN)
            st_period: Supertrend ATR period
            st_multiplier: Supertrend multiplier
            timeframe: Timeframe for indicators ("1D" or "1W")

        Returns:
            DataFrame filtered for swing setups
        """
        if results.empty or db is None:
            return pd.DataFrame()

        swing_results = []

        for _, row in results.iterrows():
            ticker = row["ticker"]

            try:
                # Use manager to fetch and attach indicators with caching
                hist_df: pd.DataFrame
                setup = [
                    {"name": "EMA_50", "func": calculate_ema, "params": {"period": 50}},
                    {
                        "name": "Supertrend",
                        "func": lambda x: calculate_supertrend(
                            hist_df["High"],
                            hist_df["Low"],
                            x,
                            period=st_period,
                            multiplier=st_multiplier,
                        )[0],
                        "params": {},
                    },
                ]

                # Fetch data and indicators via cache
                hist_df = self.manager.prepare_data(ticker, setup, days=90)

                if hist_df.empty or len(hist_df) < 10:
                    continue

                # Get latest row
                latest = hist_df.iloc[-1]

                # Skip if price is below Supertrend (RED - downtrend)
                if require_green_supertrend:
                    if latest["Close"] <= latest["Supertrend"]:
                        continue

                # Calculate swing metrics
                lookback = 10
                recent_high = hist_df["Close"].tail(lookback).max()
                pullback_pct = ((recent_high - latest["Close"]) / recent_high) * 100
                ema_distance_pct = (
                    (latest["Close"] - latest["EMA_50"]) / latest["EMA_50"]
                ) * 100
                in_uptrend = 1 if latest["Close"] > latest["EMA_50"] else 0

                # Apply filters
                if (
                    pullback_pct >= min_pullback
                    and ema_distance_pct >= 0
                    and ema_distance_pct <= max_distance_from_ema
                    and in_uptrend == 1
                ):

                    # Add swing metrics to row
                    swing_row = row.copy()
                    swing_row["Pullback_Pct"] = round(pullback_pct, 2)
                    swing_row["EMA_Distance_Pct"] = round(ema_distance_pct, 2)
                    swing_row["Recent_High"] = recent_high
                    swing_results.append(swing_row)
            except Exception:
                # Skip tickers with errors
                continue

        if not swing_results:
            return pd.DataFrame()

        filtered = pd.DataFrame(swing_results)
        # Sort by pullback strength
        filtered = filtered.sort_values("Pullback_Pct", ascending=False)

        return filtered

    def _strip_ansi(self, text: str) -> str:
        """Remove ANSI color codes from a string."""
        return re.sub(r"\033\[[0-9;]*m", "", text)

    def format_volume(self, volume: int) -> str:
        """
        Format volume to human-readable string.

        Args:
            volume: Volume in shares

        Returns:
            Formatted string (M for millions, K for thousands)
        """
        if volume >= 1_000_000:
            return f"{volume / 1_000_000:.1f}M"
        elif volume >= 1_000:
            return f"{volume / 1_000:.1f}K"
        else:
            return str(volume)

    def _load_formats(self) -> dict:
        """Load output format templates from JSON file."""
        # Check config/ folder in workspace root
        format_file = (
            Path(__file__).parent.parent.parent / "config" / "output_formats.json"
        )

        if not format_file.exists():
            # Try path relative to CWD as fallback
            format_file = Path("config/output_formats.json")

        if not format_file.exists():
            return {"default": {"columns": []}}
        try:
            with open(format_file) as f:
                return json.load(f)  # type: ignore[no-any-return]
        except Exception as e:
            print(f"Warning: Could not load format file: {e}")
            return {"default": {"columns": []}}

    def format_value(self, value: Any, format_type: str, color: str = "") -> str:
        """
        Format a value based on its type.

        Args:
            value: Value to format
            format_type: Format type (volume, price, int, str)
            color: ANSI color code to apply (e.g., GREEN, RED)

        Returns:
            Formatted string
        """
        if pd.isna(value):
            return "N/A"

        if format_type == "volume":
            formatted = self.format_volume(int(value))
        elif format_type == "price":
            formatted = f"{float(value):.2f}"
        elif format_type == "int":
            formatted = str(int(value))
        else:
            formatted = str(value)

        # Apply color if specified
        if color:
            formatted = f"{color}{formatted}{RESET}"

        return formatted

    def print_results(
        self, results: pd.DataFrame, format_name: str = "default"
    ) -> None:
        """
        Pretty print screener results using configured format.

        Args:
            results: Results DataFrame from screen_by_volume
            format_name: Format template name (default, compact, detailed)
        """
        if results.empty:
            print("[ERROR] No ETFs found matching criteria")
            return

        # Get format template
        format_template = self.formats.get(format_name, self.formats.get("default"))
        if not format_template or not format_template.get("columns"):
            print("[ERROR] Invalid format template")
            return

        columns = format_template["columns"]

        print(f"\n[RESULTS] Found {len(results)} ETFs:\n")

        # Build header
        header = "".join(f"{col['header']:<{col['width']}}" for col in columns)
        print(header)
        print("-" * len(header))

        # Print rows
        for _, row in results.iterrows():
            row_values = []
            for col in columns:
                field = col["field"]
                format_type = col["format"]
                width = col["width"]

                if field not in row:
                    value_str = "N/A"
                else:
                    value = row[field]

                    # Determine color for supertrend based on price comparison
                    color = ""
                    if field == "supertrend" and "latest_price" in row:
                        price = row["latest_price"]
                        if not pd.isna(price) and not pd.isna(value):
                            price = float(price)
                            supertrend = float(value)
                            if price > supertrend:
                                color = GREEN  # Uptrend
                            else:
                                color = RED  # Downtrend

                    value_str = self.format_value(value, format_type, color)

                # Calculate visible length (without ANSI codes) for proper padding
                visible_length = len(self._strip_ansi(value_str))
                padding_needed = max(0, width - visible_length)
                row_values.append(f"{value_str}{' ' * padding_needed}")

            print("".join(row_values))

    def fetch_and_store(
        self, ticker: str, days: int = 365, recalculate_indicators: bool = True
    ) -> None:
        """
        Fetch market data from Finnhub and store in database.

        Args:
            ticker: ticker symbol
            days: Number of days to fetch
            recalculate_indicators: Recalculate technical indicators
        """
        if not self.fetcher:
            raise ValueError("Finnhub API key required to fetch data")

        print(f"Fetching {ticker}...")
        df = self.fetcher.fetch_historical_data(ticker, days=days)

        if recalculate_indicators:
            df = add_indicators(df)

        self.db.insert_dataframe(df, ticker)
        print(f"[OK] Stored {len(df)} records for {ticker}")


ETFScreener = StockScreener
