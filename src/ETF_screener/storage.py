"""Data storage utilities for parquet files."""

import uuid
from pathlib import Path

import pandas as pd

from ETF_screener.config_loader import get_paths, sqlite_price_database
from ETF_screener.database import MarketDatabase, list_price_symbols, read_price_frame


class ParquetStorage:
    """Handle parquet data storage and retrieval."""

    def __init__(self, data_dir: str | None = None):
        """
        Initialize storage.

        Args:
            data_dir: Directory to store parquet files
        """
        if data_dir is None:
            data_dir = get_paths()["data"]["parquet"]
            self._configured_storage = True
        else:
            self._configured_storage = False
        self.data_dir = Path(data_dir)
        self._database = sqlite_price_database(self.data_dir)
        if self._database is None:
            self.data_dir.mkdir(parents=True, exist_ok=True)

    def save_etf_data(self, df: pd.DataFrame, symbol: str) -> Path:
        """
        Save market data to parquet file.

        Args:
            df: DataFrame with market data
            symbol: ETF symbol

        Returns:
            Path to saved parquet file
        """
        if self._configured_storage:
            get_paths()  # Recheck the removable drive after startup as well.
        if self._database is not None:
            with MarketDatabase(str(self._database)) as database:
                database.insert_dataframe(df, symbol)
            return self._database
        file_path = self.data_dir / f"{symbol.lower()}_data.parquet"
        temporary = file_path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            df.to_parquet(temporary, compression="snappy", index=False)
            temporary.replace(file_path)
        finally:
            temporary.unlink(missing_ok=True)
        return file_path

    def load_etf_data(self, symbol: str) -> pd.DataFrame:
        """
        Load market data from parquet file.

        Args:
            symbol: ETF symbol

        Returns:
            DataFrame with market data or empty DataFrame if file not found
        """
        if self._configured_storage:
            get_paths()
        if self._database is not None:
            return read_price_frame(self._database, symbol)
        file_path = self.data_dir / f"{symbol.lower()}_data.parquet"
        if file_path.exists():
            df = pd.read_parquet(file_path)
            return df
        else:
            return pd.DataFrame()

    def save_multiple_etfs(self, etf_dict: dict[str, pd.DataFrame]) -> dict:
        """
        Save multiple ETFs to parquet files.

        Args:
            etf_dict: Dictionary mapping symbol to DataFrame

        Returns:
            Dictionary mapping symbol to file path
        """
        results = {}
        for symbol, df in etf_dict.items():
            results[symbol] = self.save_etf_data(df, symbol)
        return results

    def list_available_etfs(self) -> list[str]:
        """
        List all available ETFs in storage.

        Returns:
            List of ETF symbols
        """
        symbols = []
        if self._configured_storage:
            get_paths()
        if self._database is not None:
            return list_price_symbols(self._database)
        for parquet_file in self.data_dir.glob("*_data.parquet"):
            symbol = parquet_file.stem.replace("_data", "").upper()
            symbols.append(symbol)
        return sorted(symbols)
