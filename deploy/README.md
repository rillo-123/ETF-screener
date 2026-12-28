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
cp -i deploy/systemd/*.service deploy/systemd/*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now etf-dashboard.service etf-market-loop.service etf-exports.timer
systemctl --user status etf-dashboard.service etf-market-loop.service etf-exports.timer
journalctl --user -u etf-market-loop.service -u etf-exports.service -f
```

For unattended operation across logout, an administrator can enable linger
with `sudo loginctl enable-linger "$USER"`. The optional mobile viewer uses
`systemctl --user enable --now etf-latest-view.service` and port 5002.
The dashboard uses port 5000. For a private tunnel from the client, substitute
your SSH host alias in `ssh -L 5001:127.0.0.1:5000 SERVER_ALIAS` and open
`http://127.0.0.1:5001`. Remote proxies and file sharing are optional and
require a separate access review. The [Samba example](samba/etf-files.share.example.conf)
limits the share to published output. Replace the account placeholder, verify
the interface names and inspect the effective configuration with `testparm -s`.
Global settings affect every share. Keep databases, credentials and models private.

Open **Backtester → Swarm** to replay the circular-hose experiment on Nasdaq
stocks in the live SQLite price store. The app compares fixed and evolving DNA
with the same seed and one founder per session for the first 200 sessions.
The [Swarm rules](../viral-swarm-rules.md) describe the experiment. Daily rent
defaults to the hose JSON, and the evolution JSON sets mutation factors.

## How refresh and scoring work

Browse `data/exports` from the project SMB share to find the CSVs and reports.
`refresh` contains the price refresh progress log and completed sessions.
`scans/kronos` groups the current Kronos exports by market and includes the
combined top 20 in `scans/kronos/combined/latest-total.csv`.
`scans/dslx/<universe>/latest.csv` lists up to 20 compression breakout prospects
per market. The ranking uses 20-session median turnover in the local quote currency,
with one match per ticker. Open **Latest CSVs** in the dashboard or visit
`/prospects/` for the mobile view and full CSV downloads. The exports timer scans
each universe after its own completed
refresh. The accompanying `latest-summary.json` records the session and coverage.
The refresh windows open at 18:15 local time in Berlin and Stockholm and 16:45
in New York. The weekday exchange closures in `config/market-closed-dates.json`
cover 2026 and 2027. Extend that file when later exchange calendars are available.
`entry_price` is the DSLX signal candle's close.
`backtests` groups holdings, equity and logs by run. `benchmarks` contains
the shadow-run reports. These copies refresh once a minute when
`etf-exports.timer` is enabled. The original job directories retain the
checkpoints, models and saved results.

```sh
cp -i deploy/systemd/etf-exports.service deploy/systemd/etf-exports.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now etf-exports.timer
```

The loop explicitly selects Xetra, Sweden and Nasdaq. It waits five minutes
between successful passes and fifteen after failures. On market completion
it intersects tracked symbols with stored bars for that session and commits
the list to `data/kronos/scan-queue.sqlite3` before recording refresh completion.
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
