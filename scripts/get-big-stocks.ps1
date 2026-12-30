# Read recent daily prices for large Nasdaq stocks without changing the screener database.
param(
    [string[]]$Symbols = @('GOOGL', 'MSFT', 'AAPL', 'AMZN', 'NVDA', 'META'),
    [ValidateRange(1, 365)][int]$Days = 30,
    [string]$CsvPath,
    [switch]$Live
)

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Project Python not found: $python"
}

$code = @'
import csv
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from ETF_screener.config_loader import get_paths
from ETF_screener.database import MarketDatabase
from ETF_screener.yfinance_fetcher import YFinanceFetcher

symbols = sys.argv[1].split(",")
days = int(sys.argv[2])
csv_path = sys.argv[3]
if csv_path == "-":
    csv_path = ""
try_live = sys.argv[4] == "1"
fetcher = YFinanceFetcher() if try_live else None
database = MarketDatabase(db_path=get_paths()["data"]["etf_db"])
rows = []
failures = []
cached = []
live_successes = 0

try:
    for symbol in symbols:
        source = "cached"
        live_error = None
        frame = None
        if try_live:
            try:
                frame = fetcher.fetch_historical_data(symbol, days=days)
                source = "live"
                live_successes += 1
            except Exception as exc:
                live_error = exc
        if frame is None:
            frame = database.get_etf_data(symbol)
            if frame is None or frame.empty:
                failures.append(symbol)
                print(f"{symbol:6} unavailable: {live_error or 'no cached data'}", file=sys.stderr)
                continue
            cached.append(symbol)
            frame = frame.rename(columns={"close": "Close", "volume": "Volume"})
            frame = frame[pd.to_datetime(frame["Date"]) >= datetime.now() - timedelta(days=days)]
            if frame.empty:
                frame = database.get_etf_data(symbol).tail(1).rename(
                    columns={"close": "Close", "volume": "Volume"}
                )
        for _, bar in frame.iterrows():
            rows.append({
                "symbol": symbol,
                "date": str(pd.Timestamp(bar["Date"]).date()),
                "close": float(bar["Close"]),
                "volume": int(bar["Volume"]),
                "source": source,
            })
        last = rows[-1]
        print(
            f'{symbol:6} {last["date"]}  close={last["close"]:.2f}  '
            f'volume={last["volume"]:,}  source={source}'
        )
finally:
    database.close()

if csv_path and rows:
    output = Path(csv_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=("symbol", "date", "close", "volume", "source"))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Saved {len(rows)} daily rows to {output.resolve()}")

if try_live:
    print(
        f"Yahoo live: {live_successes}/{len(symbols)}; "
        f"cached fallback: {len(cached)}; unavailable: {len(failures)}."
    )
else:
    print(f"Local cache: {len(cached)}/{len(symbols)}; unavailable: {len(failures)}.")
sys.exit(2 if try_live and live_successes < len(symbols) else 1 if failures else 0)
'@

$previousPythonPath = $env:PYTHONPATH
$csvArgument = if ($CsvPath) { $CsvPath } else { '-' }
$liveArgument = if ($Live) { '1' } else { '0' }
try {
    $env:PYTHONPATH = Join-Path $root 'src'
    $code | & $python - ($Symbols -join ',') $Days $csvArgument $liveArgument
    $result = $LASTEXITCODE
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
exit $result
