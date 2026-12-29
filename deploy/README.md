# Linux server deployment

The [migration plan](MIGRATION_PLAN.md) runs the dashboard backend, market
refresh, and Kronos scans on `elite-g6`. Only the browser UI stays on the PC.
The PC does not need to run those scripts or keep a separate data copy.

On 2026-12-20, the remaining Windows ETF refresh and probe scheduled tasks
were disabled at the user's request. They can be re-enabled manually in Task
Scheduler if a local fallback is needed.

On 2026-12-20, this PC reached `elite-g6` at Tailscale IP `100.105.155.33`
and name `elite-g6.tail84d5bb.ts.net` after a server reboot. Its SSH host key
matched the saved key from the former direct address. Key-based SSH login for
`ren` now works.

The dashboard binds to `127.0.0.1:5000` on the server and returns HTTP 200
locally. Tailscale Serve is not configured; the user deferred it. If private
HTTPS access is wanted later, configure it on the server:

```sh
tailscale serve --bg 5000
tailscale serve status
```

Bookmark the `https://...ts.net` URL printed by Serve on the PC. The laptop
must be signed in to the same tailnet. Tailscale controls access to the private
web address; the dashboard does not currently have a separate web login.
Serve runs in the background across server and Tailscale restarts. Do not use
Tailscale Funnel for this private dashboard.

File access uses a Samba share over the same tailnet. The target Windows path is
`\\elite-g6\etf-files` when MagicDNS resolves the server name; its Tailscale IP
can be used otherwise. Configure Samba to accept SMB only from Tailscale and
require a Samba account. Keep the project share read-only. Add a separate
writable import folder if uploads become necessary; do not edit the live
database or price store through File Explorer.

An SSH tunnel remains a fallback. The PC's `elite-g6` SSH alias now targets the
Tailscale IP. Open the tunnel from the PC with:

```powershell
ssh -L 5001:127.0.0.1:5000 ren@elite-g6.tail84d5bb.ts.net
```

Then visit `http://127.0.0.1:5001`. Keep that SSH session open while using the
dashboard. No public dashboard port is required.

The user service units in `deploy/systemd` describe the dashboard and workers.
The loop checks for newly eligible Xetra, Sweden, and Nasdaq daily
sessions, overriding the Windows refresh config's Nasdaq-only source list.
Yahoo requests are spaced at least one second apart. Failed passes wait 15
minutes before retrying. Fresh prices from a
completed market refresh queue market-specific Kronos scans in an ignored
SQLite queue. The `etf-kronos.service` processes one scan at a time. A new
event while a scan runs
stays queued, including across service restarts. Nasdaq keeps the default
`latest.csv`; Xetra and Sweden publish `latest-xetra.csv` and
`latest-sweden.csv`. Scans use the server CPU.

```mermaid
flowchart LR
    refresh[Refresh market prices] --> prices[(Price data)]
    refresh --> pending[(Scan queue)]
    pending --> kronos[Kronos scoring]
    kronos --> results[(Published results)]
    prices --> dashboard[Dashboard]
    results --> dashboard
```

The queue runs one Kronos score at a time. A new ticker event remains pending
while another score is running, and pending work survives service restarts.
The dashboard serves saved data; it does not have to run the refresh loop in a
browser session. Check the services with:

```sh
mkdir -p ~/.config/systemd/user
cp deploy/systemd/*.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now etf-dashboard.service etf-market-loop.service etf-kronos.service
```

Run the commands from `/home/ren/ETF-screener` after the server virtual
environment and data are in place. Enable linger once with
`sudo loginctl enable-linger ren`. Check service logs with:

```sh
systemctl --user status etf-dashboard.service etf-market-loop.service etf-kronos.service
journalctl --user -u etf-market-loop.service -f
journalctl --user -u etf-kronos.service -f
```

Copy `deploy/paths.local.server.example.json` to the server's ignored
`config/paths.local.json` and review it against the server's storage layout.
Local mode must enable Parquet writes so scans read refreshed prices. The SQLite database,
price Parquet files, and Kronos source and model files are ignored by Git and
must be backed up or copied separately. The deployed checkout currently includes
local uncommitted changes from `feature/kronos-research`; a plain `git pull`
will not reproduce those files until they are committed and pushed. All three
services were enabled and active after the 2026-12-20 reboot, with linger
enabled. A one-ticker Xetra scan published, and 24 focused tests passed on
Elite. The next fresh market session remains unverified; Yahoo returned HTTP
429 to a direct chart request during setup.

For the File Explorer share, use `deploy/samba/etf-files.share.example.conf` as
the Samba configuration template. Add its global interface settings to the
existing `[global]` section and its share section below. Create a Samba password
for `ren` with `sudo smbpasswd -a ren`, then check the configuration with
`testparm -s` and verify port 445 listens only on the Tailscale interface
before connecting from Windows. On a systemd distribution that calls the
service `smbd`, restart it with `sudo systemctl restart smbd` after editing.
