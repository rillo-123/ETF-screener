"""SQLite database interface for market data persistence."""

import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Optional

import pandas as pd

from ETF_screener.config_loader import get_paths, sqlite_price_database


ADDITIONAL_PRICE_FIELDS = (
    "EMA_5", "RSI", "MACD", "MACD_Signal", "MACD_Hist", "TSI", "TSI_Signal",
    "st_10_4", "st_is_green", "st_10_4_is_green", "st_is_flat", "st_is_near_flat",
    "st_10_4_is_flat", "st_10_4_is_near_flat", "st", "Recent_High", "Pullback_Pct",
    "EMA_Distance_Pct", "In_Uptrend",
)
PRICE_FRAME_FIELDS = (
    "Date", "Open", "High", "Low", "Close", "Volume", "Dividends", "EMA_50",
    "Supertrend", "ST_Upper", "ST_Lower", "Signal", *ADDITIONAL_PRICE_FIELDS,
)


def read_ohlcv(db_path: Path, ticker: str) -> pd.DataFrame:
    """Read an instrument's candles without initializing or writing to the database."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        return pd.read_sql_query(
            """SELECT date AS Date, open AS Open, high AS High, low AS Low,
                      close AS Close, volume AS Volume
               FROM etf_data WHERE ticker = ? ORDER BY date""",
            conn,
            params=(ticker.upper(),),
            parse_dates=["Date"],
        )


def read_price_frame(db_path: Path, ticker: str) -> pd.DataFrame:
    """Return the complete persisted price frame with familiar column names."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    fields = ", ".join(f"{name.lower()} AS {name}" for name in PRICE_FRAME_FIELDS)
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        return pd.read_sql_query(
            f"SELECT {fields} FROM etf_data WHERE ticker = ? ORDER BY date",
            conn, params=(ticker.upper(),), parse_dates=["Date"],
        )


def list_price_symbols(db_path: Path) -> list[str]:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as conn:
        return [ticker for (ticker,) in conn.execute("SELECT DISTINCT ticker FROM etf_data ORDER BY ticker")]


def read_kronos_history(
    db_path: Path, ticker: str, session: str, parquet: Path | None, min_bars: int,
) -> pd.DataFrame:
    """Use SQLite for the signal session and Parquet for missing warm-up history."""
    frame = read_ohlcv(db_path, ticker)
    date_limit = pd.Timestamp(session)
    frame = frame.loc[frame["Date"] <= date_limit]
    required = ["Date", "Open", "High", "Low", "Close"]
    frame = frame.dropna(subset=required)
    if (frame.empty or frame["Date"].iloc[-1] != date_limit
            or len(frame) >= min_bars or parquet is None):
        return frame
    if sqlite_price_database(parquet) == db_path.resolve():
        return frame

    history = parquet / f"{ticker.lower()}_data.parquet"
    if not history.is_file():
        return frame
    older = pd.read_parquet(history, columns=[*required, "Volume"])
    older["Date"] = pd.to_datetime(older["Date"])
    older = older.loc[older["Date"] < frame["Date"].iloc[0]].dropna(subset=required)
    return pd.concat([older, frame], ignore_index=True).sort_values("Date").drop_duplicates(
        "Date", keep="last"
    )


class MarketDatabase:
    """SQLite database for storing and querying market data."""

    def __init__(self, db_path: str | None = None):
        """
        Initialize database connection.

        Args:
            db_path: Path to the SQLite database file. Defaults to the configured path.
        """
        if db_path is None:
            db_path = get_paths()["data"]["etf_db"]
        self.db_path = Path(db_path)
        self.connection: Optional[sqlite3.Connection] = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        """Open a SQLite connection with conservative concurrency settings."""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            # Another connection may already hold the database lock during startup.
            # Fall back to the default journal mode and rely on the busy timeout.
            pass
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @staticmethod
    def _ensure_columns(
        cursor: sqlite3.Cursor,
        table_name: str,
        columns: dict[str, str],
    ) -> None:
        """Add missing columns for lightweight local schema upgrades."""
        existing = {
            str(row[1])
            for row in cursor.execute(f"PRAGMA table_info({table_name})").fetchall()
        }
        for column_name, column_type in columns.items():
            if column_name not in existing:
                cursor.execute(
                    f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}"
                )

    def _retry_locked_write(
        self, write_fn, *, retries: int = 5, delay: float = 0.15
    ) -> None:
        """Retry a short-lived SQLite lock with a fresh connection."""
        last_error: sqlite3.OperationalError | None = None
        for attempt in range(retries):
            conn = self._connect()
            try:
                write_fn(conn)
                conn.commit()
                return
            except sqlite3.OperationalError as exc:
                conn.rollback()
                last_error = exc
                message = str(exc).lower()
                if "locked" not in message and "busy" not in message:
                    raise
                if attempt >= retries - 1:
                    raise
                time.sleep(delay * (attempt + 1))
            finally:
                conn.close()
        if last_error is not None:
            raise last_error

    def _init_db(self) -> None:
        """Initialize database with schema."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        cursor = conn.cursor()

        # Create market data table with proper indexing
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS etf_data (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                date TEXT NOT NULL,
                open REAL,
                high REAL,
                low REAL,
                close REAL,
                dividends REAL DEFAULT 0,
                volume INTEGER,
                ema_50 REAL,
                supertrend REAL,
                st_upper REAL,
                st_lower REAL,
                signal INTEGER DEFAULT 0,
                revision INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_written_at TIMESTAMP,
                UNIQUE(ticker, date)
            )
            """)
        self._ensure_columns(
            cursor,
            "etf_data",
            {
                "dividends": "REAL DEFAULT 0",
                "revision": "INTEGER NOT NULL DEFAULT 0",
                "last_written_at": "TIMESTAMP",
                **{name.lower(): "REAL" for name in ADDITIONAL_PRICE_FIELDS},
            },
        )

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS etf_metadata (
                ticker TEXT PRIMARY KEY,
                name TEXT,
                issuer TEXT,
                asset_class TEXT,
                region TEXT,
                style TEXT,
                is_ucits INTEGER DEFAULT 0,
                is_leveraged INTEGER DEFAULT 0,
                is_inverse INTEGER DEFAULT 0,
                source TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS etf_shortlist_artifacts (
                ticker TEXT PRIMARY KEY,
                as_of_date TEXT NOT NULL,
                name TEXT,
                issuer TEXT,
                asset_class TEXT,
                region TEXT,
                close REAL,
                volume INTEGER,
                recent_entry_days INTEGER,
                product_score REAL,
                exposure_score REAL,
                technical_score REAL,
                final_score REAL,
                label TEXT,
                reasons_json TEXT,
                components_json TEXT,
                artifact_version TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """)

        # Create indices for efficient querying
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ticker ON etf_data(ticker)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_date ON etf_data(date)")
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_ticker_date ON etf_data(ticker, date)"
        )
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_volume ON etf_data(volume)")
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_etf_metadata_region ON etf_metadata(region)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_shortlist_label ON etf_shortlist_artifacts(label)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_shortlist_score ON etf_shortlist_artifacts(final_score DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_shortlist_asof ON etf_shortlist_artifacts(as_of_date)"
        )
        conn.commit()
        conn.close()

    def _get_connection(self) -> sqlite3.Connection:
        """Get database connection."""
        if self.connection is None:
            self.connection = self._connect()
            self.connection.row_factory = sqlite3.Row
        return self.connection

    def insert_etf_data(
        self,
        ticker: str,
        date: str,
        open_price: float,
        high: float,
        low: float,
        close: float,
        volume: int,
        ema_50: Optional[float] = None,
        supertrend: Optional[float] = None,
        st_upper: Optional[float] = None,
        st_lower: Optional[float] = None,
        signal: int = 0,
    ) -> None:
        """
        Insert or update market data record.

        Args:
            ticker: ticker symbol
            date: Trading date (YYYY-MM-DD)
            open_price: Opening price
            high: High price
            low: Low price
            close: Closing price
            volume: Trading volume
            ema_50: EMA 50 indicator value
            supertrend: Supertrend indicator value
            st_upper: Supertrend upper band
            st_lower: Supertrend lower band
            signal: Trading signal
        """

        def _write(conn: sqlite3.Connection) -> None:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO etf_data
                (ticker, date, open, high, low, close, dividends, volume, ema_50, supertrend,
                 st_upper, st_lower, signal, last_written_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(ticker, date) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    dividends = excluded.dividends,
                    volume = excluded.volume,
                    ema_50 = excluded.ema_50,
                    supertrend = excluded.supertrend,
                    st_upper = excluded.st_upper,
                    st_lower = excluded.st_lower,
                    signal = excluded.signal,
                    last_written_at = CURRENT_TIMESTAMP,
                    revision = etf_data.revision + CASE WHEN
                        etf_data.open IS NOT excluded.open OR
                        etf_data.high IS NOT excluded.high OR
                        etf_data.low IS NOT excluded.low OR
                        etf_data.close IS NOT excluded.close OR
                        etf_data.volume IS NOT excluded.volume
                    THEN 1 ELSE 0 END
                """,
                (
                    ticker.upper(),
                    date,
                    open_price,
                    high,
                    low,
                    close,
                    0.0,
                    volume,
                    ema_50,
                    supertrend,
                    st_upper,
                    st_lower,
                    signal,
                ),
            )

        self._retry_locked_write(_write)

    def insert_dataframe(self, df: pd.DataFrame, ticker: str) -> None:
        """
        Insert DataFrame of market data into database.

        Args:
            df: DataFrame with columns: Date, Open, High, Low, Close, Volume, etc.
            ticker: ticker symbol
        """
        extra_fields = tuple(name for name in ADDITIONAL_PRICE_FIELDS if name in df.columns)
        data_to_insert = []
        for _, row in df.iterrows():
            # Standardize date to YYYY-MM-DD
            if hasattr(row["Date"], "strftime"):
                date_str = row["Date"].strftime("%Y-%m-%d")
            else:
                # Try parsing if it's a string, or just use as is
                try:
                    date_str = pd.to_datetime(row["Date"]).strftime("%Y-%m-%d")
                except Exception:
                    date_str = str(row["Date"]).split(" ")[
                        0
                    ]  # Remove time component if present

            data_to_insert.append(
                (
                    ticker.upper(),
                    date_str,
                    row.get("Open"),
                    row.get("High"),
                    row.get("Low"),
                    row.get("Close"),
                    row.get("Dividends", row.get("dividends", 0.0)) or 0.0,
                    row.get("Volume", 0),
                    row.get("EMA_50"),
                    row.get("Supertrend"),
                    row.get("ST_Upper"),
                    row.get("ST_Lower"),
                    row.get("Signal", 0),
                    *(row.get(name) for name in extra_fields),
                )
            )

        def _write(conn: sqlite3.Connection) -> None:
            cursor = conn.cursor()
            fields = "".join(f", {name.lower()}" for name in extra_fields)
            placeholders = ", ?" * len(extra_fields)
            updates = "".join(f"{name.lower()} = excluded.{name.lower()},\n" for name in extra_fields)
            cursor.executemany(
                f"""
                INSERT INTO etf_data
                (ticker, date, open, high, low, close, dividends, volume, ema_50, supertrend,
                 st_upper, st_lower, signal{fields})
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?{placeholders})
                ON CONFLICT(ticker, date) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    dividends = excluded.dividends,
                    volume = excluded.volume,
                    ema_50 = excluded.ema_50,
                    supertrend = excluded.supertrend,
                    st_upper = excluded.st_upper,
                    st_lower = excluded.st_lower,
                    signal = excluded.signal,
                    {updates}revision = etf_data.revision + CASE WHEN
                        etf_data.open IS NOT excluded.open OR
                        etf_data.high IS NOT excluded.high OR
                        etf_data.low IS NOT excluded.low OR
                        etf_data.close IS NOT excluded.close OR
                        etf_data.volume IS NOT excluded.volume
                    THEN 1 ELSE 0 END
                """,
                data_to_insert,
            )

        self._retry_locked_write(_write)

    def get_etf_data(
        self,
        ticker: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        Retrieve market data for a ticker.

        Args:
            ticker: ticker symbol
            start_date: Start date (YYYY-MM-DD)
            end_date: End date (YYYY-MM-DD)

        Returns:
            DataFrame with market data
        """
        conn = self._get_connection()

        query = "SELECT * FROM etf_data WHERE ticker = ?"
        params = [ticker.upper()]

        if start_date:
            query += " AND date >= ?"
            params.append(start_date)

        if end_date:
            query += " AND date <= ?"
            params.append(end_date)

        query += " ORDER BY date"

        df = pd.read_sql_query(query, conn, params=params)

        if not df.empty:
            df["Date"] = pd.to_datetime(df["date"])
            df = df.drop("date", axis=1)

        return df

    def get_ohlcv_frames(
        self,
        tickers: list[str] | tuple[str, ...],
        *,
        chunk_size: int = 400,
        end_date: str | None = None,
    ) -> dict[str, pd.DataFrame]:
        """Load screening columns for many tickers with a bounded query count.

        DSLX evaluation only needs ticker, date, OHLC, and volume. Fetching
        those columns in SQLite-safe chunks avoids one query per instrument and
        does not materialize the persisted legacy indicator columns.
        """
        normalized = list(dict.fromkeys(str(ticker).upper() for ticker in tickers))
        if not normalized:
            return {}

        safe_chunk_size = max(1, min(int(chunk_size), 900))
        conn = self._get_connection()
        batches: list[pd.DataFrame] = []
        for offset in range(0, len(normalized), safe_chunk_size):
            chunk = normalized[offset : offset + safe_chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            cutoff = "AND date <= ?" if end_date is not None else ""
            query = f"""
                SELECT ticker, date, open, high, low, close, volume
                FROM etf_data
                WHERE ticker IN ({placeholders}) {cutoff}
                ORDER BY ticker, date
            """
            params = [*chunk, end_date] if end_date is not None else chunk
            batches.append(pd.read_sql_query(query, conn, params=params))

        populated_batches = [batch for batch in batches if not batch.empty]
        if not populated_batches:
            return {}
        combined = pd.concat(populated_batches, ignore_index=True)
        combined["Date"] = pd.to_datetime(combined["date"])
        combined = combined.drop(columns=["date"])
        return {
            str(ticker).upper(): frame.reset_index(drop=True)
            for ticker, frame in combined.groupby("ticker", sort=False)
        }

    def get_tickers(self) -> list[str]:
        """
        Get all tickers in database.

        Returns:
            List of unique ticker symbols
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT DISTINCT ticker FROM etf_data ORDER BY ticker")
        return [row[0] for row in cursor.fetchall()]

    def ticker_exists(self, ticker: str) -> bool:
        """
        Check if ticker data exists in database.

        Args:
            ticker: ticker symbol

        Returns:
            True if ticker exists
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT 1 FROM etf_data WHERE ticker = ? LIMIT 1", (ticker.upper(),)
        )
        return cursor.fetchone() is not None

    def get_latest_date(self, ticker: str) -> Optional[str]:
        """
        Get latest date for a ticker.

        Args:
            ticker: ticker symbol

        Returns:
            Latest date (YYYY-MM-DD) or None if no data
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT MAX(date) FROM etf_data WHERE ticker = ?", (ticker.upper(),)
        )
        result = cursor.fetchone()
        return result[0] if result and result[0] else None

    def get_latest_market_date(self) -> Optional[str]:
        """Get the latest trading date stored across the ETF universe."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT MAX(date) FROM etf_data")
        result = cursor.fetchone()
        return result[0] if result and result[0] else None

    def get_latest_shortlist_date(self) -> Optional[str]:
        """Get the latest artifact date stored for shortlist snapshots."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT MAX(as_of_date) FROM etf_shortlist_artifacts")
        result = cursor.fetchone()
        return result[0] if result and result[0] else None

    def get_latest_shortlist_updated_at(self) -> Optional[str]:
        """Get the last write timestamp for shortlist artifacts."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT MAX(updated_at) FROM etf_shortlist_artifacts")
        result = cursor.fetchone()
        return result[0] if result and result[0] else None

    def get_ticker_latest_dates(self) -> dict[str, str]:
        """Return the most recent stored market date for each ticker."""
        conn = self._get_connection()
        rows = conn.execute("""
            SELECT ticker, MAX(date) AS latest_date
            FROM etf_data
            GROUP BY ticker
            """).fetchall()
        return {
            str(row["ticker"] if isinstance(row, sqlite3.Row) else row[0]).upper(): str(
                row["latest_date"] if isinstance(row, sqlite3.Row) else row[1]
            )
            for row in rows
            if (row["latest_date"] if isinstance(row, sqlite3.Row) else row[1])
        }

    def get_session_write_times(self, session: date) -> dict[str, str]:
        """Return the last write time of each ticker's bar for a session."""
        conn = self._get_connection()
        rows = conn.execute(
            "SELECT ticker, COALESCE(last_written_at, created_at) "
            "FROM etf_data WHERE date = ?",
            (session.isoformat(),),
        ).fetchall()
        return {str(row[0]).upper(): str(row[1]) for row in rows if row[1]}

    def get_ticker_market_revisions(self) -> dict[str, str]:
        """Return a per-ticker cache revision that tracks same-date OHLCV edits."""
        conn = self._get_connection()
        rows = conn.execute("""
            SELECT ticker, MAX(date) AS latest_date, MAX(id) AS newest_id,
                   COUNT(*) AS candles, COALESCE(SUM(revision), 0) AS edits
            FROM etf_data
            GROUP BY ticker
            """).fetchall()
        return {
            str(row["ticker"]).upper(): (
                f"{row['latest_date']}:{row['newest_id']}:{row['candles']}:{row['edits']}"
            )
            for row in rows
        }

    def get_ticker_data(self, ticker: str, days: int = 60) -> pd.DataFrame:
        """
        Get historical price data for a ticker (last N days).

        Args:
            ticker: ticker symbol
            days: Number of days to fetch

        Returns:
            DataFrame with OHLCV and indicator data
        """
        conn = self._get_connection()

        # Modified query to be more resilient to lack of depth
        # We fetch the last N rows instead of a fixed 1-year lookback
        query = (
            "SELECT ticker, date, open, high, low, close, volume, ema_50, supertrend, st_upper, st_lower, signal "
            "FROM etf_data "
            "WHERE ticker = ? "
            "ORDER BY date DESC LIMIT ?"
        )

        # We need to be careful with pd.read_sql_query when LIMIT is used
        # SQLite parameters must be clean

        cursor = conn.cursor()
        cursor.execute(query, (ticker.upper(), int(days)))
        rows = cursor.fetchall()

        if not rows:
            return pd.DataFrame()

        columns = [
            "ticker",
            "date",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "ema_50",
            "supertrend",
            "st_upper",
            "st_lower",
            "signal",
        ]
        df_raw = pd.DataFrame(rows, columns=columns)

        # Sort back to ascending for technical analysis
        df_raw = df_raw.sort_values("date").reset_index(drop=True)

        # Do not reject a ticker solely because it has a few zero-volume days.
        # Thinly traded ETFs can legitimately have gaps while still providing
        # valid OHLC history. Liquidity/inactivity filtering belongs to the
        # universe-selection layer, not this generic historical-data accessor.

        # Ensure we don't have duplicates before renaming
        df = df_raw.drop_duplicates(subset=["date"]).copy()

        # Rename columns to match expected format
        df.columns = [
            "ticker",
            "Date",
            "Open",
            "High",
            "Low",
            "Close",
            "Volume",
            "EMA_50",
            "Supertrend",
            "ST_Upper",
            "ST_Lower",
            "Signal",
        ]
        df["Date"] = pd.to_datetime(df["Date"])

        return df

    def get_oldest_date(self, ticker: str) -> Optional[str]:
        """
        Get oldest date for a ticker in database.

        Args:
            ticker: ticker symbol

        Returns:
            Oldest date (YYYY-MM-DD) or None if no data
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT MIN(date) FROM etf_data WHERE ticker = ?", (ticker.upper(),)
        )
        result = cursor.fetchone()
        return result[0] if result and result[0] else None

    def query_by_volume(
        self,
        min_days: int = 10,
        min_volume: int = 10_000_000,
        limit: Optional[int] = None,
    ) -> pd.DataFrame:
        """
        Find ETFs with average volume above threshold in last N days.

        Args:
            min_days: Number of last days to consider
            min_volume: Minimum average volume threshold
            limit: Limit number of results (ordered by avg volume desc)

        Returns:
            DataFrame with tickers and their average volumes
        """
        conn = self._get_connection()

        query = (
            "SELECT \n"
            "    d.ticker,\n"
            "    AVG(d.volume) as avg_volume,\n"
            "    MAX(d.volume) as max_volume,\n"
            "    MIN(d.volume) as min_volume,\n"
            "    COUNT(*) as days_count,\n"
            "    MAX(CASE WHEN d.date = (SELECT MAX(date) FROM etf_data WHERE ticker = d.ticker) THEN d.open END) as open,\n"
            "    MAX(CASE WHEN d.date = (SELECT MAX(date) FROM etf_data WHERE ticker = d.ticker) THEN d.close END) as close,\n"
            "    MAX(CASE WHEN d.date = (SELECT MAX(date) FROM etf_data WHERE ticker = d.ticker) THEN d.close END) as latest_price,\n"
            "    MAX(CASE WHEN d.date = (SELECT MAX(date) FROM etf_data WHERE ticker = d.ticker) THEN d.ema_50 END) as ema_50,\n"
            "    MAX(CASE WHEN d.date = (SELECT MAX(date) FROM etf_data WHERE ticker = d.ticker) THEN d.supertrend END) as supertrend\n"
            "FROM etf_data d\n"
            f"WHERE d.date >= date('now', '-{int(min_days)} days')\n"
            "GROUP BY d.ticker\n"
            "HAVING AVG(d.volume) >= ?\n"
            "ORDER BY avg_volume DESC"
        )

        if limit:
            query += f" LIMIT {int(limit)}"

        df = pd.read_sql_query(query, conn, params=[min_volume])
        return df

    def upsert_etf_metadata(self, rows: list[dict]) -> None:
        """Insert or update ETF metadata rows used by the shortlist engine."""
        if not rows:
            return

        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.executemany(
            """
            INSERT INTO etf_metadata (
                ticker, name, issuer, asset_class, region, style,
                is_ucits, is_leveraged, is_inverse, source
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                name = excluded.name,
                issuer = excluded.issuer,
                asset_class = excluded.asset_class,
                region = excluded.region,
                style = excluded.style,
                is_ucits = excluded.is_ucits,
                is_leveraged = excluded.is_leveraged,
                is_inverse = excluded.is_inverse,
                source = excluded.source,
                updated_at = CURRENT_TIMESTAMP
            """,
            [
                (
                    row["ticker"],
                    row.get("name"),
                    row.get("issuer"),
                    row.get("asset_class"),
                    row.get("region"),
                    row.get("style"),
                    int(bool(row.get("is_ucits"))),
                    int(bool(row.get("is_leveraged"))),
                    int(bool(row.get("is_inverse"))),
                    row.get("source", "config/xetra.json"),
                )
                for row in rows
            ],
        )
        conn.commit()

    def upsert_shortlist_artifacts(self, rows: list[dict]) -> None:
        """Insert or update shortlist snapshot rows."""
        if not rows:
            return

        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.executemany(
            """
            INSERT INTO etf_shortlist_artifacts (
                ticker, as_of_date, name, issuer, asset_class, region, close, volume,
                recent_entry_days, product_score, exposure_score, technical_score,
                final_score, label, reasons_json, components_json, artifact_version
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                as_of_date = excluded.as_of_date,
                name = excluded.name,
                issuer = excluded.issuer,
                asset_class = excluded.asset_class,
                region = excluded.region,
                close = excluded.close,
                volume = excluded.volume,
                recent_entry_days = excluded.recent_entry_days,
                product_score = excluded.product_score,
                exposure_score = excluded.exposure_score,
                technical_score = excluded.technical_score,
                final_score = excluded.final_score,
                label = excluded.label,
                reasons_json = excluded.reasons_json,
                components_json = excluded.components_json,
                artifact_version = excluded.artifact_version,
                updated_at = CURRENT_TIMESTAMP
            """,
            [
                (
                    row["ticker"],
                    row["as_of_date"],
                    row.get("name"),
                    row.get("issuer"),
                    row.get("asset_class"),
                    row.get("region"),
                    row.get("close"),
                    row.get("volume"),
                    row.get("recent_entry_days"),
                    row.get("product_score"),
                    row.get("exposure_score"),
                    row.get("technical_score"),
                    row.get("final_score"),
                    row.get("label"),
                    row.get("reasons_json"),
                    row.get("components_json"),
                    row.get("artifact_version"),
                )
                for row in rows
            ],
        )
        conn.commit()

    def get_shortlist(
        self, limit: Optional[int] = 50, label: Optional[str] = None
    ) -> pd.DataFrame:
        """Return the persisted shortlist snapshot sorted by recommendation quality."""
        conn = self._get_connection()

        query = (
            "SELECT * FROM etf_shortlist_artifacts "
            "WHERE (? IS NULL OR label = ?) "
            "ORDER BY CASE label "
            "WHEN 'Buy' THEN 0 "
            "WHEN 'Watch' THEN 1 "
            "ELSE 2 END, final_score DESC, ticker ASC"
        )
        params: list[object] = [label, label]

        if limit is not None:
            query += f" LIMIT {max(1, int(limit))}"

        return pd.read_sql_query(query, conn, params=params)

    def prune_old_data(self, days_to_keep: int = 365) -> int:
        """
        Delete records older than specified number of days.

        Args:
            days_to_keep: Number of days to keep (default 365)

        Returns:
            Number of records deleted
        """
        if sqlite_price_database() == self.db_path.resolve():
            return 0
        retention_days = int(days_to_keep)
        if retention_days < 1:
            raise ValueError("days_to_keep must be at least 1")

        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute(
            "DELETE FROM etf_data WHERE date < date('now', '-' || ? || ' days')",
            (retention_days,),
        )

        deleted_count = cursor.rowcount
        conn.commit()
        return deleted_count

    def prune_incomplete_data(self) -> int:
        """Delete candles without a complete OHLC body."""
        conn = self._get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            DELETE FROM etf_data
            WHERE open IS NULL
               OR high IS NULL
               OR low IS NULL
               OR close IS NULL
            """)
        deleted_count = cursor.rowcount
        conn.commit()
        return deleted_count

    def close(self) -> None:
        """Close database connection."""
        if self.connection:
            self.connection.close()
            self.connection = None

    def __enter__(self):
        """Context manager entry."""
        return self

    def __exit__(self, exc_type, _exc_val, _exc_tb):
        """Context manager exit."""
        self.close()


# Preserve imports from existing client scripts.
ETFDatabase = MarketDatabase
