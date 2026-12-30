# Ubuntu server deployment

The [cutover checklist](MIGRATION_PLAN.md) covers backups and verification.
The user services expect a checkout in `~/ETF-screener` with a Linux virtual
environment in `.venv`. Change all unit paths together for a different location.
Use a dedicated account with access to the data. The dashboard and latest CSV
viewer listen on loopback. Neither provides separate user authentication.

## Prepare the checkout

From the repository root, install the project dependencies and prepare the Kronos
source, models, price files and database separately. Git excludes these assets.
Use [the example](paths.local.server.example.json) to create
`config/paths.local.json` only if a local file does not already exist. Review
both settings on existing installations. Local Parquet writes must be enabled
for the scorer to see new prices. Check the environment before starting workers.

```sh
PYTHONPATH=src .venv/bin/python -c 'import uvicorn, torch, pyarrow, ETF_screener'
mkdir -p ~/.config/systemd/user
cp -i deploy/systemd/*.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now screener-dashboard.service screener-market-loop.service
systemctl --user status screener-dashboard.service screener-market-loop.service
journalctl --user -u screener-market-loop.service -f
```

For unattended operation across logout, an administrator can enable linger
with `sudo loginctl enable-linger "$USER"`. The optional mobile viewer uses
`systemctl --user enable --now screener-latest-view.service` and port 5002.
The dashboard uses port 5000. For a private tunnel from the client, substitute
your SSH host alias in `ssh -L 5001:127.0.0.1:5000 SERVER_ALIAS` and open
`http://127.0.0.1:5001`. Remote proxies and file sharing are optional and
require a separate access review. The [Samba example](samba/screener-files.share.example.conf)
limits the share to published output. Replace the account placeholder, verify
the interface names and inspect the effective configuration with `testparm -s`.
Global settings affect every share. Keep databases, credentials and models private.

On an existing installation, stop and disable the older dashboard, market-loop,
and latest-view units before enabling their renamed counterparts. They use the
same ports and data. Disable the former `screener-exports.timer` with
`systemctl --user disable --now screener-exports.timer` after updating the
market-loop code. Enable `screener-kronos.service` only if you intend to run
queued scoring.

Open **Backtester → Swarm** to replay the circular-hose experiment on Nasdaq
stocks in the live SQLite price store. The app compares fixed and evolving DNA
with the same seed and one founder per session for the first 200 sessions.
The [Swarm rules](../viral-swarm-rules.md) describe the experiment. Daily rent
defaults to the hose JSON, and the evolution JSON sets mutation factors.

## How refresh and scoring work

The market loop checks for new listings about once an hour. It reads the Nasdaq
Trader symbol directory, Xetra's tradable instruments file, and the Nasdaq
Stockholm and Copenhagen Main Market and First North share lists. Norway uses
the BrokeStockBroker Oslo directory with Yahoo `.OL` symbols. The first
successful check records a baseline for each feed and initializes the Norway
and Denmark catalogues. Later checks add newly listed symbols to the tracked
market catalogue. Existing listings and exclusions are preserved.

To register a symbol manually, run the command below from the repository root.
Replace `NEWCO` and the company name with the actual Yahoo ticker and name.

```sh
.venv/bin/python scripts/add-market-ticker.py nasdaq NEWCO --name "New Company"
```

Use `xetra` with a `.DE` symbol, `sweden` with a `.ST` symbol, `norway`
with a `.OL` symbol, or `denmark` with a `.CO` symbol. Use
`--etf` for funds. The server picks up additions on its next refresh pass,
even if the latest session was already checked. DSLX evaluates the ticker once
it has a current-session bar and applies the strategy's existing filters.

Run `.venv/bin/python scripts/audit-market-tickers.py` to compare the tracked
catalogues with current exchange listings and write
`data/exports/refresh/ticker-audit.csv`. Filter the CSV on
`missing_from_feed` to find symbols to review. A missing symbol can reflect
a rename, a venue transfer, a symbol mismatch, or a delisting. Spotlight
entries are outside the automated listing comparison.

After confirming a delisting, run
`.venv/bin/python scripts/audit-market-tickers.py --mark-delisted MARKET TICKER`.
This marks the ticker in its market catalogue so future refreshes and screens
skip it. Its stored price history stays available.

Browse `data/exports` from the project SMB share to find the CSVs and reports.
`refresh` contains the price refresh progress log and completed sessions.
`scans/kronos` groups the current Kronos exports by market and includes the
combined top 20 in `scans/kronos/combined/latest-total.csv`.
`scans/dslx/<strategy>/<universe>/latest.csv` lists up to 20 prospects per
strategy and market. The ranking uses 20-session median turnover in the local
quote currency, with one match per ticker. Each strategy's `all-markets.csv`
combines the latest market files and keeps each row's market rank and session
date. Open **Latest CSVs** in the dashboard or visit
`/prospects/` for the mobile view and full CSV downloads. The server screens
each eligible ticker as soon as its current session bar is saved, and updates the
ranking for each strategy during the refresh. Save a valid `.dslx` file in
`strategies/dslx/` to add it to all configured markets. The publisher picks
it up on its next pass and can screen the latest completed session from saved prices.
Removing a strategy file moves its published results to
`data/continuous/retired-dslx/` on the next pass and removes it from the picker.
The accompanying `latest-summary.json` records
the session, coverage and whether the refresh is complete.
The refresh windows open at 18:15 local time in Berlin and Stockholm, 17:15
in Oslo, 17:45 in Copenhagen, and 16:45 in New York. The weekday exchange
closures in `config/market-closed-dates.json`
cover 2026 and 2027. Extend that file when later exchange calendars are available.
`entry_price` is the DSLX signal candle's close.
`backtests` groups holdings, equity and logs by run. `benchmarks` contains
the shadow-run reports. The market loop checks for updated files about once a
minute, including during long price refreshes. The original job directories
retain the checkpoints, models and saved results.

The loop selects Xetra, Sweden, Nasdaq, Norway and Denmark. It waits five minutes
between successful passes and fifteen after failures. For markets with queued
Kronos scoring, it intersects tracked symbols with stored bars for that session
and commits the list to `data/kronos/scan-queue.sqlite3` before recording refresh completion.
A retry can therefore recover symbols from earlier partial passes.

The serial CPU worker checks each symbol against current filters and retries
individual failures after five minutes. It publishes up to 20 results as scores
arrive. A new session starts with empty exports. Check the session and counts
in the matching summary before relying on the CSV. Default files are Nasdaq,
with `-xetra` and `-sweden` suffixes for the other markets. The combined
`latest-total.csv` ranks up to 20 unique ticker symbols using the latest
session available for each universe. The universe and signal date appear in
each row. If a symbol appears in multiple universes, its highest score wins.
If the current sessions have no scored rows, the combined file displays
the most recent scored sessions with `stale=True`. The worker requires a
SQLite bar for the signal date and can fill older lookback history from Parquet.
Each file is replaced
individually. Avoid running a batch publisher targeting the same files at the
same time. The queue produces raw scores without calibration, so its qualified
CSV has headers only. Per-ticker exports under `data/kronos/ticker-runs` are
separate from batch history. Monitor disk usage and back up runs before cleanup.
