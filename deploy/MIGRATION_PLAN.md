# Server migration plan

## Intended split

- The browser UI remains on the Windows PC. The dashboard backend runs on
  `elite-g6` and serves current data at a private HTTPS address through
  Tailscale Serve. The laptop joins the tailnet and opens that address directly.
- `elite-g6` runs unattended market refresh and serial Kronos scans. The GUI's
  manual actions also run on the server backend.
- The server owns its refresh state, SQLite database, price Parquet files,
  Kronos model files, and published scan results. No routine refresh or scan
  script needs to run on the PC, and no server-to-PC data copy is required.
- The server stays powered and connected independently of the laptop. It
  finishes eligible market refreshes and queued scans while the laptop is off.
  The GUI shows the last successful data date and any pending or failed work.

## What is already in this checkout

- `scripts/server-refresh-loop.py` checks eligible Xetra, Sweden, and Nasdaq
  sessions and queues a scan after a market reports fresh prices.
- `scripts/server_kronos_queue.py` stores pending scans in SQLite and executes
  one market at a time. Nasdaq publishes the default latest files; Xetra and
  Sweden use market labels.
- `deploy/systemd/etf-dashboard.service`, `etf-market-loop.service`, and
  `etf-kronos.service` describe the dashboard backend and two server workers.
- These deployment files and several related code changes are uncommitted in the
  PC and server checkouts. The server checkout cannot be reproduced by `git pull`
  alone yet. All three user services were confirmed enabled and active after
  reboot, with linger enabled. A bounded Xetra ticker scan published, and 24
  focused tests passed on Elite.
- The next fresh market session has not been observed. A direct Yahoo chart
  request returned HTTP 429 on 2026-12-20. The refresh worker waits 15 minutes
  after a failed pass.
- Tailscale Serve has no configuration. Automatic approval review rejected
  enabling it because the dashboard has no separate web login, and the user
  chose to defer private browser access.

## Cutover sequence

1. **Network:** Confirm `elite-g6` keeps a network route when the laptop sleeps,
   including a default route, DNS, and outbound HTTPS. SSH reached the server
   over Tailscale after its 2026-12-20 reboot. Its default route, DNS, and
   outbound HTTPS were confirmed from the server.
2. **Reproducible code:** Review and commit the relevant working tree changes,
   then update the server checkout from that commit. Keep unrelated local work
   out of the deployment checkpoint.
3. **Server data and environment:** Confirm the server's ignored
   `config/paths.local.json` points to server-local storage with Parquet writes
   enabled. Copy or rebuild the SQLite database, price Parquet files, and
   `data/kronos/source` and `data/kronos/models`. These are not supplied by Git.
   Confirm the server virtual environment can import the dashboard's dependencies
   and run the Kronos model on CPU.
4. **Services:** Install and enable the dashboard, market-loop, and Kronos user
   services. Enable linger for `ren` so they continue after logout. Inspect
   `systemctl --user status` and `journalctl --user` for all three services.
5. **End-to-end check:** Observe a completed eligible market refresh, verify new
   candles in SQLite and Parquet, and verify that the queue starts a scan and
   publishes the expected market CSV. Check restart behavior with a pending
   queue entry.
6. **Web access:** Configure Tailscale Serve to proxy the dashboard's localhost
   port in the background. Bookmark the private HTTPS URL on the laptop. Confirm
   the page opens after a laptop restart without an SSH command, and remains
   unavailable to devices outside the tailnet. Confirm dashboard pages, current
   market dates, saved scans, and a bounded manual action all use server data.
7. **File access:** Add a Samba share reachable only over Tailscale and map it
   in Windows File Explorer as `\\elite-g6\etf-files` (or use the server's
   Tailscale IP if name resolution is unavailable). Share the project files
   read-only for browsing and copying. If uploads are needed, provide a
   separate writable import folder. Do not allow direct edits to the live
   SQLite database, price Parquet store, or model files through the share.
8. **Cutover:** The user chose to stop local scripts after the three server
   services were confirmed active. On 2026-12-20, the Windows evening refresh,
   full Nasdaq refresh, and Nasdaq recovery probe tasks were disabled; two
   older ETF tasks were already disabled. Private web access was deferred.
   Observe the next eligible market refresh when Yahoo access recovers.

## Acceptance checks

- All three server services recover after a reboot without an interactive login.
- A fresh market session leads to a completed refresh, one queued Kronos scan,
  and the correct latest CSV for that market.
- The PC browser opens one bookmarked HTTPS address after laptop startup, sees
  data prepared by the server, and can start manual actions without local
  scripts or a manually started tunnel.
- The PC can open the mapped server folder in File Explorer and copy files over
  Tailscale, without opening SMB to the LAN or public internet.
- The deployment can be recreated from a commit plus separately backed-up
  machine-specific data and model files.
