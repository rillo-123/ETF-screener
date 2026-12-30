# ETF-screener

Technical analysis and swing-trade screening for Nasdaq, Stockholm, and Xetra listings.

For a machine-readable map of important files, see `repo_index.json`. Its paths
are relative to the repository root.

For ongoing work, use `tasks.md` for objectives and completion checks and
`diary.md` for dated updates and resume points. Earlier notes are in `progress.md`.

## Features

- 📊 **Finnhub Integration** - Fetch real-time and historical XETRA exchange data
- 📈 **Technical Indicators**:
  - EMA 50 (Exponential Moving Average)
  - Supertrend Indicator
  - Automated buy/sell signals
- 💾 **Parquet Storage** - Efficient data persistence with Apache Arrow
- 📉 **Visualization** - Professional charts with matplotlib
- 🔍 **Swing Trading Focus** - Screen by liquidity, trend, and strategy signals
- ⚡ **CLI Interface** - Simple command-line tools for data fetching and analysis

## External storage

See the [Kingston storage guide](reference/storage-setup.md) for USB paths, cache limits, and the focused Nasdaq history setup.

## Dashboard development

For JavaScript changes, see the [dashboard feature guide](src/ETF_screener/dashboard/static/js/dashboard/README.md). It maps each feature to its file and explains how to check changes without a JavaScript build step.

## Quick Start

### Setup

```powershell
.\ensure-venv.ps1
pip install -r requirements.txt
```

`requirements.txt` and `pyproject.toml` are kept in sync for runtime dependencies.

To rebuild a stock universe, run `python scripts/generate_universe.py nasdaq` or
`python scripts/generate_universe.py sweden`. Use `--output PATH` to select a
different JSON file. The Swedish command extends the existing catalog with
First North and Spotlight symbols.

For focused Nasdaq price history, use `python scripts/nasdaq_history.py prepare`
for the initial download or `python scripts/nasdaq_history.py top-up` for
completed-session updates. Each action has its own `--help` options.

### Kronos Small (local research model)

For every control and result column, see the [Kronos Research GUI guide](reference/kronos-gui.md).

Kronos Small is installed separately from the screener's runtime dependencies.
Start the server with `.\run.ps1`, open `http://127.0.0.1:5000` in a browser,
then select **Kronos Research**. Choose a market, scan size, minimum daily
turnover and price, minimum recent volume relative to its baseline, minimum
20-session return, minimum daily range, maximum 20-session drawdown, net profit
target, trading sessions, and model paths. Click
**Find next-open candidates**; no ticker entry is needed. The tab selects recent,
liquid histories with active volume and daily movement, positive 20- and
50-session returns, a close above the 20-session average, a 20-session average
above a rising 50-session average, and bounded recent drawdown. Histories with
an adjacent 5× price-scale break in the model context are excluded.
Kronos ranks that subset. Relative volume compares the median of the latest
five sessions with the preceding 55; drawdown is the largest close-to-close
drop from a prior peak in the latest 20 sessions. The default scan scores 10
symbols with eight model paths each; larger runs can take several minutes. An
optional DSLX file adds a comparison flag. **Validate probabilities for these
settings** runs a dated historical backtest using the same candidate rules,
enters at the next actual open, and checks two separate outcomes: whether a
sale at the close of session `n` has a positive net return after trading friction,
and whether the net `p`% target is touched at any time through session `n`.
Each outcome has its own model path score and calibration. Its later-date holdout
must improve the Brier score over a constant-rate baseline by at least 5%
before a subsequent scan shows an estimate and 95% date-bootstrap range.
The minimum probability of profit control filters validated deadline-profit
estimates; the default is 50%. It does not turn an unvalidated raw score into a
probability. Validation is specific to the market, target, horizon, path count,
and candidate settings, and can take many minutes. If validation fails or is
unavailable, the table shows no probability. Historical selection uses the
current ticker catalogue, so delisted stocks missing from it can bias the
estimate. A target touch does not guarantee a sell fill. When the stock-specific
profit model fails validation, the tab shows the held-out cohort's observed
deadline-profit frequency as a group benchmark, never as a per-stock forecast.
The ranked table has a trend gauge for the actual 20-session return on a fixed
−50% to +50% scale. Larger moves
fill the bar; 50-session return and recent drawdown are separate columns. The
tab shows progress,
saved runs, CSV download, and a stop button. Results are stored in
`data/kronos/dashboard-runs`; validation studies are stored in
`data/kronos/calibration-runs`. Raw path scores remain research output, not
probabilities.

The official source is in `data/kronos/source`, and the model and matching
tokenizer are in `data/kronos/models`. These downloaded files are ignored by Git.
The project `.venv` has CUDA PyTorch, `einops`, `huggingface_hub`, and
`safetensors` installed for this model. The research CLI selects the NVIDIA GPU
when available and accepts `--device cpu` for a CPU run.

To load the local weights in PowerShell:

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location) 'data\kronos\source')
@'
from model import Kronos, KronosTokenizer, KronosPredictor
tokenizer = KronosTokenizer.from_pretrained('data/kronos/models/Kronos-Tokenizer-base')
model = Kronos.from_pretrained('data/kronos/models/Kronos-small')
predictor = KronosPredictor(model, tokenizer, max_context=512)
print('Kronos Small ready')
'@ | .\.venv\Scripts\python.exe -
```

This setup only loads the model; the research tab runs it separately from
the live screening rules.

To score local stock histories and compare against DSLX, run the research CLI:

```powershell
.\.venv\Scripts\python.exe scripts\kronos_target_research.py backtest `
  --tickers AAPL MSFT NVDA --start 2025-01-01 --end 2026-08-31 `
  --profit-pct 25 --days 30 --paths 16 --step 30 `
  --dslx strategies\dslx\simple_green.dslx `
  --output data\kronos\research-001
```

Each output directory contains `observations.csv` and `summary.json`. The CLI
uses only candles available on each signal date, enters at the next actual open,
and records both net profit at the session `n` close and a net target touch
within the following trading sessions. It reserves
the later signal dates for evaluation and excludes training observations whose
outcome deadline reaches that period. A calibration is available only when the
historical sample is large enough and improves the holdout Brier score over a
constant-rate baseline. This is an initial check, not proof of future accuracy.
`raw_score` and `raw_profit_score` are fractions of sampled model paths, not
calibrated probabilities.
Use `score` with the same options and a new output path
to rank the latest snapshots; `--calibration-summary` can supply an eligible
historical summary for probability estimates. Live future timestamps currently
use weekdays, so exchange holidays need a calendar before production use.
Use `--reuse-observations PATH_TO_CSV` in `backtest` mode to compare another
DSLX file against the same saved Kronos paths without rerunning the model.
Reused observations recheck target outcomes and data quality against the current
local histories.

### Root Entry Scripts

The main PowerShell entry surface is the root `run.ps1` frontend. It routes into the implementation scripts under `scripts/` so you only need one top-level launcher:

```powershell
.\run.ps1
.\run.ps1 -Screener
.\run.ps1 -Screener -NoBrowser
.\run.ps1 -Tests -Parallel
.\run.ps1 -Discovery -StrategyPath strategies/ -Plot 1
.\run.ps1 -MovieScan -TickerFilter '%ETF%'
.\run.ps1 -Backtest -Entry "(ema_10 -gt ema_30)" -Exit "(rsi_14 -gt 75)"
.\run.ps1 -FilteredPlots EXS1.DE EUNG.DE -Lookback 20
.\run_dashboard.ps1
.\run_all_tests.ps1
.\refresh-nasdaq.ps1
.\run-kronos-scan.ps1
.\run-kronos-follow-through.ps1
```

`.\run.ps1` starts the dashboard server at `http://127.0.0.1:5000`; open that
address in a browser. `.\run.ps1 -Screener` starts the same server and prints a
link to the Screener tab. The launcher does not open a browser automatically.
The underlying launcher implementations live under `scripts/`.
Less frequent tools live in `scripts/`, including `scripts/update-devtools.ps1`, `scripts/workflow_milestone.ps1`, and `scripts/workflow_update_plan_progress.ps1`. The root `run.ps1` also routes discovery, backtests, churn, plots, and vulture checks to their implementations there.

### ETF Fund Finder (free Yahoo-powered MVP)

Start the dashboard with `run.ps1`, then open [http://127.0.0.1:5000/fund-finder](http://127.0.0.1:5000/fund-finder). The Fund Finder is a focused UCITS ETF browser: filter the curated starter universe by asset class, issuer, accumulating/distributing policy, and maximum annual fee, then select funds for a side-by-side product comparison.

The main dashboard uses Yahoo Finance for changing market data such as price history and volume. Product facts that Yahoo does not reliably provide for UCITS ETFs (ISIN, TER, domicile, replication, and distribution policy) live in `config/ucits_catalogue.json`; verify those facts against the issuer before investing.

### Milestone Convention

In this repo, "set the milestone" means:

1. Update the root `plan.md`, the detailed `plan/` companion files, and `progress.md`.
2. Run the full quality gate with `.\run.ps1 -Tests`.
3. Fix remaining bugs until all checks pass.
4. Commit and push the finished checkpoint.

`.\scripts\workflow_milestone.ps1` is the publish/checkpoint command for that flow. It updates the docs, runs the gate, attempts light automatic cleanup, and commits/pushes only when the repo is green.

### Market-data providers

For a small, read-only check of large Nasdaq stocks, run
`scripts/get-big-stocks.ps1`. It prints the latest daily close and volume for
GOOGL, MSFT, AAPL, AMZN, NVDA, and META. Add `-CsvPath data/big-stocks.csv` to
save the returned daily rows, or pass `-Symbols GOOGL,MSFT` to narrow the list.
By default it reads saved local prices without contacting Yahoo. Add `-Live` to
try the same Yahoo connection as the screener; if Yahoo returns no data, it falls
back to the saved prices. Output and CSV rows show `source=live` or
`source=cached` and the market date. The `-Live` summary reports how many Yahoo
requests actually succeeded, and exits with code 2 if any did not. It does not
refresh the screener database.

Yahoo remains the default and requires no credentials. The refresh service,
dashboard, cache-miss helpers, and shared CLI fetch paths construct providers
through one adapter factory, so storage and screening no longer depend on a
specific vendor.

Select Finnhub for a PowerShell session with:

```powershell
$env:STOCK_SCREENER_MARKET_DATA_PROVIDER = "finnhub"
$env:FINNHUB_API_KEY = "your_api_key_here"
./run.ps1
```

Return to Yahoo with:

```powershell
$env:STOCK_SCREENER_MARKET_DATA_PROVIDER = "yahoo"
```

The Finnhub adapter sends the key in the `X-Finnhub-Token` header, supports
incremental daily/weekly/monthly candle windows, shares the GUI cancellation
path, and uses conservative process-wide pacing. Its official documentation
currently marks historical stock candles as **Premium Access Required**, so a
free API key may authenticate successfully but still receive a permission
error from that endpoint.

Optional pacing overrides:

```powershell
$env:STOCK_SCREENER_YAHOO_REQUEST_INTERVAL = "1.0"
$env:STOCK_SCREENER_FINNHUB_REQUEST_INTERVAL = "1.0"
$env:STOCK_SCREENER_FINNHUB_RATE_BACKOFF = "60"
```

New providers implement `MarketDataProvider` in
`src/ETF_screener/market_data_provider.py` and are registered in
`create_market_data_provider`; refresh, persistence, and GUI code require no
provider-specific branches.

### Get Finnhub API Key

1. Sign up at [finnhub.io](https://finnhub.io)
2. Get your free API key
3. Set environment variables:
   ```powershell
   $env:STOCK_SCREENER_MARKET_DATA_PROVIDER = "finnhub"
   $env:FINNHUB_API_KEY = "your_api_key_here"
   ```

### Fetch and Analyze Market Data

```powershell
# Fetch data for single ETF (1 year history)
stock-screener fetch EXS1 --days 365

# Fetch multiple ETFs
stock-screener fetch EXS1 EUNG EONS

# Specify custom data and plot directories
stock-screener fetch EXS1 EUNG --data-dir "./etf_data" --plot-dir "./etf_charts"

# Use different data source (default: yfinance)
stock-screener fetch EXS1.DE --source yfinance
```

### List Saved Tickers

```powershell
stock-screener list
stock-screener list --data-dir custom_data_dir
```

## CLI Usage Guide

### Discovery Commands

Discover and validate ETF tickers:

```powershell
# Discover a few specific tickers
stock-screener discover EXS1.DE EUNG.DE XESC.DE

# Discover ALL XETRA ETFs from justETFs (slow but comprehensive ~5-10 min)
stock-screener discover-all --workers 5

# Extract ETFs from Deutsche Börse CSV (from reference/ directory)
stock-screener extract

# Custom output locations (stored in config/ by default)
stock-screener discover-all --etfs-file config/etfs.json --blacklist-file config/blacklist.json
```

### Screener Commands

Screen tickers by volume and technical criteria:

```powershell
# Screen all tickers in the database with default settings (10M min volume, last 10 days)
stock-screener screener

# Screen for specific technical setups
stock-screener screener --supt green                 # Only GREEN Supertrend (price > supertrend)
stock-screener screener --supt red                   # Only RED Supertrend (price < supertrend)
stock-screener screener --supt red --red-streak 10   # Reversal scanner (10+ consecutive RED days)
stock-screener screener --swing                      # Pullback scanner (price dipped to EMA50 in uptrend)

# Use conditional volume filters (supports K/M notation)
stock-screener screener --volume-gte 500k            # Volume greater than or equal to 500,000
stock-screener screener --volume-lt 1M               # Volume less than 1 million
stock-screener screener --close-gt 100               # Price greater than 100

# Screen specific ETFs with custom volume threshold
stock-screener screener EXS1.DE EUNG.DE XESC.DE --aVol 50k --days 20

# Use human-friendly volume notation everywhere
stock-screener screener --aVol 100K --days 20      # 100 thousand shares
stock-screener screener --aVol 1.5M --days 20      # 1.5 million shares
stock-screener screener --aVol 50000 --days 20     # Raw number

# Get top 20 tickers instead of default 10
stock-screener screener --nofEtfs 20 --aVol 100K

# Output in different formats
stock-screener screener --format default             # Full view: volume, prices, EMA50, supertrend
stock-screener screener --format compact             # Minimal view: ticker, volume only
stock-screener screener --format detailed            # Extended view: min volume + all indicators
stock-screener screener --format swing               # Special view for pullback setups

# Keep only recent data (prune older records)
stock-screener screener --aVol 50K --keep-days 90   # Prune data older than 90 days
```

### Output Formats

The screener supports multiple output formats via `output_formats.json`:

**Default Format** (comprehensive):
```
Ticker   Avg Vol      Max Vol      Open       Close      Latest     EMA50      Supertrend   Days
EUNL.DE  378.1K       1.2M         123.45     124.56     124.56     120.00     125.00       20
VDIV.DE  289.4K       950.0K       45.67      46.78      46.78      44.50      47.00        20
```

**Compact Format** (minimal):
```
Ticker     Avg Volume      Max Volume      Days
EUNL.DE    378.1K          1.2M            20
VDIV.DE    289.4K          950.0K          20
```

**Detailed Format** (extended):
```
Shows all fields including min volume and all technical indicators
```

### Volume Notation

The `--aVol` parameter supports friendly notation:

```powershell
stock-screener screener --aVol 100       # 100 shares
stock-screener screener --aVol 100K      # 100,000 shares
stock-screener screener --aVol 1M        # 1,000,000 shares
stock-screener screener --aVol 1.5M      # 1,500,000 shares
```

### Configuration

CLI flags are defined in `commands.json` for easy customization:

```json
{
  "screener": {
    "flags": {
      "--nofEtfs": {"default": 10},
      "--aVol": {"default": "10M"},
      "--days": {"default": 10}
    }
  }
}
```

Modify defaults without touching Python code!

### Common Scenarios

**Quick volume screening (5-10 seconds):**
```powershell
stock-screener screener --aVol 50K --days 10 --format compact
```

**Deep analysis with technical indicators:**
```powershell
stock-screener screener EXS1.DE EUNG.DE --aVol 30K --days 30 --format default
```

**Find high-liquidity tickers:**
```powershell
stock-screener screener --aVol 500K --nofEtfs 20 --format compact
```

**Maintenance - clean old data:**
```powershell
stock-screener screener --keep-days 180  # Prune records older than 6 months
```

### Database Refresh & Management

The `refresh` command incrementally fills/extends your SQLite database from the CSV file.

**Implicit vs Explicit Refresh:**
- **Explicit:** Use `stock-screener refresh --depth 365` for batch operations and bulk data loading
- **Implicit:** Snippets automatically fetch missing data on-demand (lazy-loading)

Choose based on your workflow:

- Use `refresh` for daily/bulk maintenance and ETF discovery workflows
- Use snippets for exploratory analysis without setup overhead

### Automated Refresh

#### DSLX compression breakout backtest

Run the saved compression breakout and its parameter variants against local
Parquet history.

```bash
.venv/bin/python scripts/dslx_compression_backtest.py \
  --settings config/backtests/dslx-compression-breakout.json \
  --output data/exports/backtests/optimization/compression-breakout
```

In the settings JSON, `variants` maps each name to the thresholds it changes.
The runner adds the saved DSLX baseline and accepts `atr_min_pct`,
`volume_multiple`, `rsi_floor`, `ema_slope_floor`, and `scan_sessions`.
Use an empty `variants` object for the baseline alone. Set `--prices` to use
a different Parquet directory.
Use `config/backtests/dslx-compression-nasdaq.json` as the settings file
to screen the full Nasdaq equity catalogue. Its manifest records excluded
tickers with missing Parquet files or insufficient historical coverage.
This preset uses 69 prior sessions, the amount needed for the saved rule's
EMA-50 slope over 20 sessions. Settings can raise `warmup_sessions` for a
study that requires longer histories.
To test a different portfolio exit with the same prices and entry signals,
pass the original run folder to `--signal-study`. The
`config/backtests/dslx-compression-nasdaq-profit-trail.json` preset retains
75% of peak net profit after a +2% net close, with the original 5% initial
stop before activation.

Prior-session DSLX signals determine which stocks can be bought at actual
Monday opens. The portfolio settings govern sizing, exits, and fees. The
runner selects the highest-return variant in the first window, `tuning`,
then reports later windows separately. The output includes the frozen
inputs, `selected.dslx`, `comparison.csv`, and trades and equity by window
and variant. Use a new output directory for each run.

#### Nasdaq Kronos reinvestment backtest

From the Ubuntu checkout, start a background run and follow its progress.
Choose a new output directory for each distinct study. Portfolio defaults
are in `config/kronos-reinvest-backtest.json`. Use `--settings PATH` for a
different JSON file. Command-line flags take precedence.

```bash
.venv/bin/python -u scripts/kronos_reinvest_backtest.py --background \
  --start 2026-01-01 --end 2026-12-31 --output data/kronos/reinvest-backtests/2026
tail -f data/kronos/reinvest-backtests/2026/run.log
```

The defaults start with $100,000 and allow up to 10 distinct stocks.
On each eligible Monday, the backtest splits available cash evenly across
as many highest-ranked unheld tickers with a positive raw Kronos score as
the cash balance and open slots allow. Each purchase must be at least
$5,000 and is capped at $15,000, including entry fees. Unused cash and
stop proceeds carry forward to the next scheduled entry. The cap applies
at purchase. Holdings can grow above it as prices rise.

The screener and Kronos use prices known at the previous close. The
default exits are the 5% net stop, the trailing stop, and end-of-run
liquidation. The 15% forecast target remains in the scoring model.
The `trailing_drawdown_pct` setting adds a 10% trailing stop once a position
closes in net profit. The stop uses the highest profitable closing price
since entry and takes effect the next session. The initial stop still sets
the minimum exit threshold. Set `--trailing-drawdown-pct 0` to run the original
fixed-stop strategy, including when resuming older checkpoints.
To reproduce the separate 2025 weekly rotation trial, use
`--settings config/backtests/2025-rotation/weekly-rotation.json`. Its first purchase
splits all cash across up to ten positive-profit candidates. On later Mondays,
the backtest can replace the weakest holding by net return since purchase
if both positions have a current score and the new candidate scores higher.
The replacement uses the sale proceeds. Stop and trailing-stop rules stay active.
Gap exits use the open. If both thresholds are touched intraday, the stop
wins. The default `trade_schedule` is `monday`. Buys, price-triggered
exits and time exits execute only on open Mondays. A weekday price breach
that reverses before Monday does not fill. The equity curve and trailing
peak still use each trading day's close. Monday holidays are skipped.
The last eligible Monday is for liquidation only. Any subsequent sessions
show the cash balance. Use `--trade-schedule daily` to trade on every open
session. The summary flags any liquidation using a stale price.

Use `--capital`, `--max-positions`, `--min-position-size`, `--position-size`,
`--target-pct`, or `--stop-pct` to change portfolio settings. Use
`--take-profit` or `--holding-days` to enable those exits. Screener filters and the
Kronos path count, candidate count and forecast horizon default to
`config/kronos-scan.json`. Override the latter three via `paths`,
`max_candidates` or `forecast_sessions` in the backtest JSON, or their
corresponding command-line flags. A holding limit and the Kronos
forecast horizon in trading sessions are separate parameters.
Run `--help` for the other options. On Windows use
`python scripts/kronos_reinvest_backtest.py` from the project virtual
environment with the same arguments.

The output contains the frozen price inputs, per-date rankings, a session
checkpoint, `trades.csv`, `equity.csv`, and `summary.json`. The live
`holdings.csv` adds a column after a buy or the session's sales. Dates
without a change have no column. The sales column lists any remaining
holdings first, then the removed tickers with an exit code. The codes are
`T` for the target, `SL` for stop loss, `TS` for trailing stop, `TIME` for
the holding limit, `END` for final liquidation, and `END*` for final
liquidation using the last available mark. Each column includes the
day's closing portfolio value in dollars.
The live `equity.csv` starts with the opening cash balance and records cash
plus market value at every session close, including sessions with no trades.
When using `--holdings-csv`, the daily values are also exported alongside it
with an `-equity.csv` suffix. The trade log records all exits. Rerun an
interrupted job with the same arguments and output folder to resume.
A snapshot that ends before the requested date produces partial-period
results. Choose a new output directory once later prices are available.
The current Nasdaq catalogue can introduce survivorship bias in historical
results.

#### Unattended Kronos scan after Nasdaq

For a full manual Nasdaq refresh from the repository root, run
`.\refresh-nasdaq.ps1`. It uses `config/logon-refresh.json` and starts the
configured Kronos scan after a completed refresh. The interactive launcher
shows a progress bar and a text update every 25 processed tickers, then shows
progress for the follow-up scan.
During Nasdaq trading hours, a manual refresh includes today's provisional
daily candle. Set `max_intraday_age_hours` in `config/logon-refresh.json`
(default `4`) to skip tickers whose current-session candle was written more
recently than that many hours ago. Scheduled refreshes still wait until 16:45
New York time and recheck provisional candles after the session is complete.

The database refresh launcher runs a Kronos score scan after a Nasdaq refresh
finishes. Tickers for which Yahoo returns no data are recorded as failures in the
refresh summary, but they do not prevent this scan when the remaining refresh
completed. A deferred or interrupted refresh does not start Kronos. The scheduled
scan uses `config/kronos-scan.json`; set `enabled` to `false` to turn it off.
For a one-off Kronos scan, `run-kronos-scan.ps1` accepts each setting in that
JSON as a PowerShell parameter. Supplied values override the JSON for that run
without changing the file. For example:

```powershell
.\run-kronos-scan.ps1 -ProfitPct 10 -Days 45 -MaxCsvTickers 20
```

This writes `latest-max-csv-tickers-20-profit-pct-10-days-45.csv` (and matching
qualified CSV and summary JSON) under `data/kronos/automated-runs/`. A run with
no overrides keeps the `latest.csv` name. Use `-PublishRun <run-id>` to retry
publication from the SQLite archive without forecasting again.
After the evening refresh and Kronos scan, the configured Nasdaq DSLX screen
runs on the saved prices without starting a second database refresh.
The 23:00 evening task now finishes the eligible Nasdaq session in one run;
the 100-ticker request limit remains for idle and recovery-probe checks. The
no-data circuit breaker still stops a run if the provider repeatedly fails.
Transient Yahoo connection and timeout errors get up to three attempts, with
2- and 4-second delays before retries. Missing-price responses and rate limits
retain their separate handling. The refresh log prints the first ten ticker
failures and every hundredth failure with its exception type and message.
The launcher waits up to 155 seconds for the configured external price drive
to become ready at startup. If that drive disconnects during a refresh, the
worker stops promptly. Parquet is saved before SQLite marks a ticker current.
After an interrupted write, `scripts/repair-external-price-history.py` audits
Nasdaq Parquet dates against SQLite; pass `--apply` to merge newer local rows
into lagging Parquet files while keeping older Parquet history.
Before that full run, the evening worker asks Windows to stay awake, waits
`wake_settle_seconds` (30 seconds by default), and checks that both configured
`probe_symbols` return bars for the latest eligible Nasdaq session. It retries
up to `readiness_attempts` (4) with `readiness_retry_seconds` (45) between
attempts. If Yahoo is still unavailable, it logs the failure and defers the
refresh and Kronos scan. These settings are in `config/logon-refresh.json`.
Its `max_20d_return_pct` is set to 25, excluding stocks already up more than
25% over the last 20 sessions before model scoring. Change that value or pass
`--max-20d-return-pct` for a one-off scan.

The scan stores each completed run in `data/kronos/automated-runs.sqlite3`.
Its `runs` and `observations` tables can be queried in DBeaver; the `artifacts`
table keeps exact copies of the original CSV and JSON files. To migrate older
dated run folders, first preview with
`.\run-kronos-scan.ps1 -MigrateArchive -DryRun`. Use `-MigrateArchive` alone
to copy completed runs into SQLite and retain the folders. After verifying
backups and stopping concurrent writers, `-MigrateArchive -RemoveArchived`
syncs available observations to history and removes verified folders.
Previously truncated exports cannot reconstruct missing rows. Conflicting
run IDs stop migration. Each published file is replaced individually.
`latest.csv` includes raw results. `latest-qualified.csv` includes only rows
with a validated profit probability meeting the configured threshold.
Without calibration it contains just the header. See the [Ubuntu deployment
guide](deploy/README.md) for per-ticker scoring and server setup.
`data/kronos/automated-runs/investing.csv` contains the published tickers in a
single `Symbol` column for Investing.com's watchlist CSV import. It is refreshed
with each successful default scan; named scans publish `investing-<label>.csv`.
Score runs also place a `valuation_assessment` column after `signal_date`.
Only the ten highest `raw_score` rows are assessed using current Yahoo
fundamentals; other rows are blank. The dated run saves the fetched metrics
and any provider errors in the archived `valuation-snapshot.json`. These conservative
labels are screening cues, not intrinsic-value estimates.
Dashboard score runs are stored in `data/kronos/dashboard-runs.sqlite3` and
remain available through the dashboard's run list and CSV download. Calibration
studies retain their folders because matching studies are referenced by path.
Completed unattended and dashboard score runs also accumulate in
`data/kronos/history.parquet`. Each observation keeps its run ID, source,
completion time, signal date, raw scores, and the settings used for that run.
Importing the same saved run again does not duplicate its rows. This Parquet
file retains the full scored observations; the SQLite archive stores the
published subset and exact run exports. New score runs update both archives.
This is a forecast record; future realized outcomes are not filled in
automatically.
The script reads the configured parquet store, including an external store in
`config/paths.local.json`, so it sees the histories just updated by the refresh.
When a matching historical validation exists, the scan attaches its validated
estimates automatically; `--no-auto-calibration` disables that lookup.

Run the saved scan settings with one PowerShell command:

```powershell
.\run-kronos-scan.ps1
```

This runs the configured scan with the project virtual environment. For a
one-off override, call the Python entry point directly:

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
.\.venv\Scripts\python.exe scripts\run-kronos-scan.py --max-stocks 50 --paths 16 --profit-pct 20 --days 20
```

Run `scripts\run-kronos-scan.py --help` for every candidate filter, model,
market, DSLX, calibration, and output parameter. A manual run does not refresh
market data first. The scheduled launcher records scan progress and failures in
its database refresh log.


The Issue-023 continuous runner refreshes the configured universes, evaluates the
configured and discovered DSLX jobs, and atomically publishes the newest-date matches to
`data/continuous/latest_matches.csv`. Configure it in
`config/continuous_runner.json`.

The checked-in service configuration refreshes Nasdaq only. It uses the same
incremental 180-day, two-worker refresh settings as the dashboard's manual
refresh path, so already-current symbols are skipped instead of being fetched
again. Xetra and Sweden remain available through their manual refresh paths.

The configuration's `mode` is used when no mode flag is supplied. Command-line
`--once` or `--continuous` explicitly overrides it. Runner logs rotate at the
configured size/count and redact common API-key, token, secret, and bearer-token
forms before writing.

```powershell
# Validate without refreshing or screening
stock-screener-continuous --config config/continuous_runner.json --validate-config

# Run one complete cycle
stock-screener-continuous --config config/continuous_runner.json --once

# Keep running until stopped
stock-screener-continuous --config config/continuous_runner.json --continuous
```

The dashboard's **Load Precomputed Matches** button reads this CSV without
starting a refresh or DSLX evaluation. The CSV is a current snapshot: only rows
from the newest entry date are retained, and a successful no-match cycle writes
a header-only file.

For Windows, run `src/ETF_screener/scripts/setup-auto-refresh-task.ps1` as an
administrator. It installs an idempotent, hidden, at-logon Task Scheduler entry
for the signed-in user with overlapping instances disabled. The task uses the
existing interactive session, so Windows Hello PIN sign-ins work without a
stored account password. It runs only while that user is signed in. This is the
supported service-like setup and has no additional Python dependency.

A true Windows Service can host the same command with a service wrapper such as
WinSW or NSSM:

```text
.venv\Scripts\python.exe -m ETF_screener.continuous_runner
  --config config\continuous_runner.json --continuous
```

Set the service working directory to the repository root, redirect output to a
bounded log, and configure stop to send process termination so the runner can
finish its graceful shutdown. The repository intentionally keeps this wrapper
external: the core runner is portable and does not require Windows-only service
APIs.

To start the quiet refresh worker manually in the background, run:

```bat
scripts\run-background-refresh.bat
```

It uses the project virtual environment and runs one cycle from
`config\continuous_runner.json` (Nasdaq only by default). Progress is written to
`logs\startup-refresh.log`.

To update the selected market data once at each Windows logon,
install the separate current-user Startup entry:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install-logon-database-refresh.ps1
```

This runs an incremental yfinance refresh with two workers and writes progress
to `logs\logon-database-refresh.log`. It skips a second launch while one is
already running. Run `scripts\logon-database-refresh.bat` to start the same
refresh manually. To disable the logon job, remove `Stock Screener Database
Refresh.lnk` from your Windows Startup folder.

To also check for new daily data while the signed-in computer is idle, install
the current-user scheduled task:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install-idle-database-refresh.ps1
```

Windows checks every 30 minutes when idle and network access is available.
The task will not wake a sleeping computer. The logon and idle workers share a
record of which market sessions they have checked. They estimate availability
using weekday closing times plus a 45-minute buffer in each market's time zone.
Exchange holidays and provider delays can differ from that estimate. The latest
idle run that did work is written to `logs\idle-database-refresh.log`. To
disable idle checks, disable **Stock Screener Idle Database Refresh** in Task Scheduler.

For evening weekday use, install the overnight profile. It refreshes at 23:00
local time on weekdays, after Nasdaq has reached its estimated data-ready time,
so the next evening's session is ready in advance. The selected markets are
listed in `config/logon-refresh.json`; the current setting is Nasdaq only. Friday's
run also prepares data for flexible weekend use. The profile removes the logon
shortcut and disables the idle task and the older continuous runner, if present.
After the selected market session has finished updating, the job runs the
configured DSLX screen once and publishes its current matches:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install-evening-refresh-profile.ps1
```

If the older **Stock Screener Auto-Refresh** task was installed with administrator
rights, run this command in an Administrator PowerShell window so it can be
disabled and stopped.

This requires the computer to be signed in, connected to AC power, and able to
wake for scheduled tasks. If a run is missed because the computer is off, the
task waits until the next scheduled evening; it does not start a long refresh
when you next log on. Each background run checks at most 100 Nasdaq tickers,
paces Yahoo requests at least two seconds apart, and keeps successful updates.
The remaining symbols stay due for later runs. Twelve consecutive no-data
results stop the current batch early. A separate task probes AAPL and MSFT
every two hours while Windows is idle, signed in, on AC power, and online; it
does not wake the computer. Only if both have the latest eligible session does
it start another bounded Nasdaq batch. Xetra and Sweden are excluded from these
automatic jobs. You can still refresh manually from the dashboard.

When Yahoo returns newer history for a ticker but no bar for the latest eligible
session, the saved history is kept and that ticker is deferred until the next
market session. Explicit no-data errors are deferred to the next session too.
A missing current-session candle alone does not promote the ticker to the
blacklist; repeated explicit no-data errors retain the existing 14-day rule.

To install just the **Stock Screener Evening Database Refresh** task, use:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install-idle-database-refresh.ps1 -Wake
```

The AC power plan must allow wake timers. The evening task uses the same worker
and session record as the idle task. The latest evening invocation is recorded
in `logs\evening-database-refresh.log`, including recent Windows resume events
and whether Windows identified the task as the wake source. The log also records
the network interface state, readiness attempts, and `YAHOO_DIAGNOSTIC` entries
with the underlying provider error type when available.
If another refresh is active, the evening task waits up to three hours, then
checks which market sessions still need work. The refresh worker asks Windows
to stay awake until it exits.

- **`auto-refresh.ps1`**: Thin launcher for the continuous runner.
- **`auto-refresh.bat`**: A launcher for the PowerShell script.
- **Progress Tracking**: Status is written to `data/continuous/status.json` and
  output is logged to `logs/continuous-runner.log`.

**Key concept**: `--depth` specifies how many days of history to keep, counting *back from today*.
- `--depth 365` = fetch/maintain data from 365 days ago until today
- `--depth 90` = fetch/maintain data from 90 days ago until today

**Smart incremental updates:**
- **New tickers**: Fetches full depth from scratch (365 days ago → today)
- **Existing with partial data**: Extends history to reach target depth
- **Already complete**: Skips (no duplicate fetches)
- **Blacklisted**: Skipped by default (optional override)

```powershell
# Standard refresh - maintains 1 year of data (only fills gaps before oldest)
stock-screener refresh --depth 365

# Light refresh - maintains last 90 days
stock-screener refresh --depth 90

# Deep history - maintains 2 years of data
stock-screener refresh --depth 730

# Re-validate blacklisted tickers (e.g., if some were delisted but now active)
stock-screener refresh --depth 365 --include-blacklist

# Force full re-fetch of everything (slow, useful for maintenance)
stock-screener refresh --depth 365 --force

# From custom CSV location
stock-screener refresh --depth 365 --csv-file path/to/your/etfs.csv

# Using specific validated ETF list
stock-screener refresh --depth 365 --etfs-file data/my_etfs.json
```

**Example workflow (incremental daily updates):**
```powershell
# Day 1: Initial load - fetch data from 365 days ago to today
stock-screener refresh --depth 365
# Result: Tickers fetched with data spanning 365 days

# Day 2: Quick update (only adds 1 new day of data)
stock-screener refresh --depth 365
# Result: For each ticker, checks if it has 365 days. If oldest is >365 days ago, extends back.
# ✓ New: 2000
# ↻ Extended: 0
# ✗ Failed: 5
# ⊘ Skipped: 100
# 📊 Total: 2105/2105

# Day 3+: Regular updates (most tickers already at full depth)
stock-screener refresh --depth 365
# Result: Only tickers that don't span full 365 days are updated
# ✓ New: 0
# ↻ Extended: 0
# ✗ Failed: 5
# ⊘ Skipped: 2100 (already have 365 days)
# 📊 Total: 2105/2105
```

### Swing Trading Workflows

**Find swing-ready setups (price near EMA50 in uptrend):**
```powershell
stock-screener screener --swing --aVol 100K --days 30

# With tighter pullback requirement (2% from high)
stock-screener screener --swing --swing-pull 2.0 --aVol 100K

# Looser pullback (5% from high)
stock-screener screener --swing --swing-pull 5.0 --aVol 100K
```

**Filter by Supertrend color:**
```powershell
# Only GREEN Supertrend (price > supertrend = uptrend)
stock-screener screener --supt green --days 20 --aVol 50K

# Only RED Supertrend (price < supertrend = downtrend)
stock-screener screener --supt red --days 20 --aVol 50K

# RED Supertrend with minimum reversal signal (10+ RED days)
stock-screener screener --supt red --red-streak 10 --days 20 --aVol 50K
```

**Weekly Supertrend analysis (longer-term trend):**
```powershell
stock-screener screener --supt green --timeframe 1W --days 30

# Adjust sensitivity with st-multiplier (default 3.0)
stock-screener screener --supt green --timeframe 1W --st-multiplier 2.5 --days 30
```

**Conditional filtering:**
```powershell
# Price greater than 100
stock-screener screener --close-gt 100 --aVol 50K

# EMA value less than 50
stock-screener screener --ema-lt 50 --aVol 50K

# Volume greater than 500K shares
stock-screener screener --volume-gte 500000 --days 10

# Multiple conditions (AND logic)
stock-screener screener --close-gte 50 --close-lte 150 --ema-gt 40 --aVol 100K
```

**Detailed swing analysis:**
```powershell
stock-screener screener --swing --swing-pull 2.0 --format detailed --aVol 100K --st-multiplier 3.0
```

### Discovery & Validation Workflows

**Initial setup - discover and validate all XETRA ETFs:**
```powershell
# Extract from Deutsche Börse CSV
stock-screener extract

# Or discover from complete list (slower, ~5-10 minutes)
stock-screener discover-all --workers 10

# Custom ETF validation
stock-screener discover EXS1.DE EUNG.DE EONS.DE --etfs-file data/my_etfs.json
```

**Update discovery to new output location:**
```powershell
stock-screener discover-all --etfs-file data/new_etfs.json --blacklist-file data/new_blacklist.json --workers 5
```

### End-to-End Workflows

**Complete fresh start:**
```powershell
# 1. Extract and validate all ETFs from CSV
stock-screener extract

# 2. Refresh database with 1 year of history
stock-screener refresh --depth 365

# 3. Screen for high-volume ETFs
stock-screener screener --aVol 100K --days 20 --format compact

# 4. Analyze swing setups with detailed output
stock-screener screener --swing --aVol 50K --format detailed
```

**Daily trading preparation:**
```powershell
# 1. Quick refresh (last 30 days only - fast)
stock-screener refresh --depth 30

# 2. Find current swing opportunities
stock-screener screener --swing --aVol 50K --swing-pull 2.0 --days 20

# 3. Check uptrend confirmation (GREEN Supertrend)
stock-screener screener --supt green --aVol 50K --format detailed

# 4. Weekly perspective
stock-screener screener --supt green --timeframe 1W --aVol 50K
```

**Weekly analysis (find strong trends):**
```powershell
# 1. Full data refresh
stock-screener refresh --depth 365

# 2. Screen high-liquidity ETFs
stock-screener screener --aVol 500K --format compact --days 20

# 3. Find GREEN weekly trends
stock-screener screener --supt green --timeframe 1W --aVol 100K --format detailed

# 4. Identify reversal candidates (RED 10+ days)
stock-screener screener --supt red --red-streak 10 --aVol 50K --format default
```

**Maintenance - prune old data and refresh:**
```powershell
# Keep only last 6 months
stock-screener screener --keep-days 180

# Refresh with current data
stock-screener refresh --depth 180

# Screen with pruned data
stock-screener screener --aVol 50K --format compact
```

### Performance Tips

**Fast screening (existing data only):**
```powershell
# Use pre-cached data, no fetching
stock-screener screener --aVol 50K --days 10 --format compact
# Takes <5 seconds
```

**Faster refresh (shallow history):**
```powershell
# Fetch only 30 days instead of 365
stock-screener refresh --depth 30
# Takes ~2-3 minutes for 2000+ ETFs
```

**Parallel worker optimization:**
```powershell
# More workers = faster but higher API load
stock-screener discover-all --workers 10  # Fast but aggressive

# Conservative, lower load
stock-screener discover-all --workers 3   # Slower but gentler
```


## Data Folder Structure

All data files are now organized into subfolders for clarity and maintainability:

```
data/
├── backtests/                 # Backtest result CSVs (backtest_*.csv)
├── discovery/                 # Discovery results, multi-strategy, custom script results
│   ├── discovery_results_*.csv
│   ├── multi_strategy_results.csv
│   └── custom_script_results.csv
├── movie_scans/               # Movie scan result CSVs (movie_scan_*.csv)
├── test_results/              # Test result TXT files (test_results_*.txt)
├── market-data/               # Local market database and annual SQLite snapshots
├── parquet/                   # All .parquet data files
├── cache/                     # Cached/intermediate files
├── vulture_report.txt         # Lint/report output
└── organize_data.ps1          # Script to organize files into subfolders

plots/
├── exs1_analysis.png          # Full technical analysis chart
├── eung_analysis.png
└── ...
```

**Note:** All code and scripts have been updated to use these new locations. If you have legacy files in `data/`, run `data/organize_data.ps1` to move them into the correct subfolders.


## Parquet Data Format

Each parquet file contains:

- **Date** - Trading date
- **Open** - Opening price
- **High** - High price
- **Low** - Low price
- **Close** - Closing price
- **Volume** - Trading volume
- **EMA_50** - 50-period exponential moving average
- **Supertrend** - Supertrend indicator value
- **ST_Upper** - Upper band of supertrend
- **ST_Lower** - Lower band of supertrend
- **Signal** - Trading signal: 1 (buy), -1 (sell), 0 (neutral)

## Python Snippets

Quick analysis scripts for ad-hoc database exploration without needing CLI commands or notebook setup.

These are standalone Python scripts you can run directly or use as templates for your own analysis.

**Key feature:** Snippets automatically fetch missing data from yfinance on-demand, calculate indicators, and cache it. No need to run `stock-screener refresh` first!

### Quick Start

```powershell
# Find all overbought ETFs (RSI > 70)
python snippets/example_overbought.py

# Find all oversold ETFs (RSI < 30)
python snippets/example_oversold.py

# Find overbought ETFs still in uptrend (RSI > 70 AND Price > EMA50)
python snippets/example_rsi_ema.py

# Find tickers that were oversold in last 30 days
python snippets/example_oversold_period.py

# Demo auto-fetch behavior
python snippets/example_auto_fetch.py
```

**No refresh needed!** Snippets handle data fetching automatically.

### Available Examples

**`snippets/example_overbought.py`** - Find overbought conditions
```python
from ETF_screener.snippets import Snippet

with Snippet() as snippet:
    overbought = snippet.filter_overbought(rsi_threshold=70)
    for ticker, rsi in overbought:
        print(f"{ticker}: RSI={rsi:.1f}")
```

**`snippets/example_oversold.py`** - Find oversold conditions
```python
with Snippet() as snippet:
    oversold = snippet.filter_oversold(rsi_threshold=30)
    for ticker, rsi in oversold:
        print(f"{ticker}: RSI={rsi:.1f}")
```

**`snippets/example_rsi_ema.py`** - Combine multiple filters
```python
with Snippet() as snippet:
    # RSI > 70 AND Price > EMA50 (strong uptrend)
    for ticker in snippet.iterate_tickers():
        df = snippet.get_data(ticker)
        latest = df.iloc[-1]
        if latest['RSI'] > 70 and latest['Close'] > latest['EMA_50']:
            print(f"{ticker}: RSI={latest['RSI']:.1f}")
```

### Snippet Helper Class

The `Snippet` class provides convenient methods for database iteration and filtering:

- `iterate_tickers()` - Iterator over all database tickers
- `get_data(ticker, days=60)` - Fetch latest N days with indicators pre-calculated
- `filter_overbought(rsi_threshold=70)` - Find RSI > threshold
- `filter_oversold(rsi_threshold=30)` - Find RSI < threshold
- `filter_by_ema(above_ema=True)` - Filter by price vs EMA50
- `filter_by_supertrend(color="green")` - Filter by trend direction
- `find_oversold_in_period()` - Find tickers that were oversold at any point in period
- `find_overbought_in_period()` - Find tickers that were overbought at any point in period

**Auto-fetch feature:** By default, `get_data()` automatically fetches from yfinance if data is missing or insufficient:

```python
from ETF_screener.snippets import Snippet

with Snippet() as snippet:
    # First call: fetches from yfinance, caches it
    df = snippet.get_data("EXS1.DE")
    
    # Disable auto-fetch if you only want cached data
    with Snippet(auto_fetch=False) as snippet_cached:
        df = snippet_cached.get_data("EXS1.DE")  # Returns cached only
```

See [snippets/README.md](snippets/README.md) for full API and pattern examples.

## Python API Reference

### StockScreener (Volume Screening)

```python
from ETF_screener import StockScreener, MarketDatabase

# Initialize database and screener
db = MarketDatabase()
screener = StockScreener(db=db)

# Screen by volume
results = screener.screen_by_volume(
    min_days=10,
    min_avg_volume=50000,
    max_results=10
)

# Print with custom format
screener.print_results(results, format_name="default")
```

### MarketDatabase (SQLite)

```python
from ETF_screener import MarketDatabase
import pandas as pd

# Use the configured database:
db = MarketDatabase()

# Insert DataFrame with price and indicator data
df = pd.DataFrame({...})
db.insert_dataframe(df, ticker="EXS1.DE")

# Query by volume
high_vol = db.query_by_volume(min_volume=50000, min_days=20)

# Check if ticker exists
if db.ticker_exists("EXS1.DE"):
    latest_date = db.get_latest_date("EXS1.DE")

# Prune old data (>365 days)
deleted = db.prune_old_data(days_to_keep=365)

db.close()
```

### YFinanceFetcher (Real Data)

```python
from ETF_screener import YFinanceFetcher

fetcher = YFinanceFetcher()

# Fetch single ETF
df = fetcher.fetch_historical_data("EXS1.DE", days=365)

# Fetch multiple ETFs
data = fetcher.fetch_multiple_etfs(["EXS1.DE", "EUNG.DE"], days=365)
```

### FinnhubFetcher (Legacy)

```python
from ETF_screener import FinnhubFetcher

fetcher = FinnhubFetcher(api_key="your_api_key")

# Fetch single ETF
df = fetcher.fetch_historical_data("EXS1", days=365)

# Fetch multiple ETFs
data = fetcher.fetch_multiple_etfs(["EXS1", "EUNG", "EONS"], days=365)
```

### Technical Indicators

```python
from ETF_screener import add_indicators

# Your DataFrame must have: Date, Open, High, Low, Close, Volume
df_with_indicators = add_indicators(df)

print(df_with_indicators[["Date", "Close", "EMA_50", "Supertrend", "Signal"]])
```

### Data Storage

```python
from ETF_screener import ParquetStorage


# New default location for parquet files:
storage = ParquetStorage(data_dir="data/parquet")

# Save ETF data
storage.save_etf_data(df, "EXS1")

# Load ETF data
df = storage.load_etf_data("EXS1")

# List all saved ETFs
etfs = storage.list_available_etfs()
```

### Plotting

```python
from ETF_screener import PortfolioPlotter

plotter = PortfolioPlotter(output_dir="plots")

# Plot single ETF analysis
plotter.plot_etf_analysis(df_with_indicators, "EXS1")

# Plot multiple ETFs
etf_data = {"EXS1": df1, "EUNG": df2}
plotter.plot_multiple_etfs(etf_data)
```

## Example Workflow

```python
from ETF_screener import (
    FinnhubFetcher,
    add_indicators,
    ParquetStorage,
    PortfolioPlotter
)

# Initialize components
fetcher = FinnhubFetcher(api_key="your_key")
storage = ParquetStorage(data_dir="data")
plotter = PortfolioPlotter(output_dir="plots")

# Fetch data
symbols = ["EXS1", "EUNG", "EONS"]
etf_data = fetcher.fetch_multiple_etfs(symbols, days=365)

# Calculate indicators
for symbol, df in etf_data.items():
    etf_data[symbol] = add_indicators(df)

# Save and plot
storage.save_multiple_etfs(etf_data)
plotter.plot_multiple_etfs(etf_data)

# Analyze signals
for symbol, df in etf_data.items():
    buy_signals = (df["Signal"] == 1).sum()
    sell_signals = (df["Signal"] == -1).sum()
    print(f"{symbol}: {buy_signals} buy, {sell_signals} sell signals")
```

## XETRA ETF Examples

Popular large-cap XETRA ETFs for swing trading:

| Symbol | Name | Focus |
|--------|------|-------|
| EXS1 | iShares EURO STOXX 50 UCITS ETF | European Large-Cap |
| EUNG | iShares MSCI World UCITS ETF | Global Broad Market |
| EONS | Xtrackers Euro Stoxx 50 UCITS ETF | European Blue Chips |

## Testing

```powershell
.\run.ps1 -Tests
```

PowerShell scripts use Pester 5. Install or update the current-user copy once,
then run the PowerShell suite directly:

```powershell
.\scripts\install-pester.ps1
.\scripts\run_pester.ps1
```

Use `.\run.ps1 -Tests -Pester` to run pytest followed by Pester. Pester is also
included automatically in `.\run.ps1 -Tests -Full`, `-All`, and
`-QualityGate`. Tests live in `tests/powershell/` and do not create scheduled
tasks, start persistent processes, or perform market-data refreshes.

Or run specific tests:

```powershell
pytest tests/test_indicators.py -v
pytest tests/test_storage.py -v
pytest tests/test_data_fetcher.py -v
pytest tests/test_plotter.py -v
```

## Development

### Code Quality

```powershell
black src/ tests/
isort src/ tests/
flake8 src/ tests/
mypy src/
```

### Tools

- **Code formatter**: black
- **Import sorter**: isort
- **Linter**: flake8
- **Type checker**: mypy

## Module Overview

- **data_fetcher.py** - Finnhub API integration for fetching XETRA data
- **indicators.py** - Technical analysis calculations (EMA 50, Supertrend, signals)
- **storage.py** - Parquet file persistence for efficient data storage
- **plotter.py** - Visualization with matplotlib for technical analysis charts
- **main.py** - CLI interface for fetching and analyzing ETF data

## Requirements

- Python 3.8+
- pandas >= 2.0.0
- matplotlib >= 3.8.0
- pyarrow >= 14.0.0
- requests >= 2.32.3
- numpy >= 1.24.0

## License

MIT

## Disclaimer

This tool is for educational and research purposes. Trading involves significant risk. Always conduct thorough due diligence and consider consulting with a financial advisor before making trading decisions.

