# Work diary

This is the short, dated record of what happened and where to resume. Read it
alongside [tasks.md](tasks.md): tasks define the objective, state, and completion
checks; diary entries record work done, findings, verification, and the next
action. [progress.md](progress.md) remains the earlier chronological project log.

Add an entry after each substantive work session. Put the newest entry first.
Reference task IDs when applicable, and update the task state or completion
checks in `tasks.md` when the work changes them. Record failed checks and blockers
as clearly as successful ones. Keep each entry concise enough to scan on return.

## 2026-12-20 — Deployed Elite workers

- Disabled the Windows evening refresh, full Nasdaq refresh, and Nasdaq
  recovery probe scheduled tasks after the user chose server-only script
  execution. Two older ETF tasks were already disabled; no local project
  process or Startup shortcut was running.
- Key-based SSH now works. Elite has an independent default route, DNS, and
  outbound HTTPS. The dashboard, market-loop, and Kronos user services were
  enabled and active after reboot, with linger enabled.
- Backed up the old worker files under `/tmp/etf-deploy-20261220/backup` on
  Elite, then installed the per-ticker refresh and Kronos workers. The old
  market-wide Sweden scan had repeatedly failed its candidate gate; the new
  queue skips ineligible tickers rather than retrying the whole market.
- Ran a bounded live scan for `GXI.DE` from the saved 2026-12-18 Xetra session.
  It published `latest-xetra.csv`; the new queue drained. The dashboard returned
  HTTP 200 on localhost. All 24 focused refresh, queue, and loop tests passed
  in Elite's live checkout.
- Yahoo returned HTTP 429 on a direct chart request. The loop now waits 15
  minutes after failed refreshes. The next newly eligible market session still
  needs observation; old and new working trees remain uncommitted.
- Automatic approval review rejected enabling Tailscale Serve because it would
  expose the dashboard to the tailnet without a separate dashboard login.
  The user deferred private web access; the workers run without it.

## 2026-12-20 — Resumed Elite automation

- Confirmed Elite answers SSH over Tailscale after reboot and its host key
  matches the saved key for its former direct address. Login for `ren` still
  fails; the user is setting up SSH key access. Server routes, services, and
  data remain unverified.
- Made the server refresh loop request Xetra, Sweden, and Nasdaq explicitly;
  the shared Windows refresh config lists only Nasdaq. Buffered ticker scan
  events until each market refresh completes and emit them before recording
  the completed-session checkpoint.
- Added regression cases for completed versus partial handoff and server market
  selection. `git diff --check` passes. Tests could not run because the PC's
  `.venv` points to a missing Python executable and WSL is unavailable.
- Next: after SSH key access works, inspect server routes, Python environment,
  data paths, and service state before enabling the three user services.

## 2026-12-20 — Clarified server migration

- Only the browser UI remains on the Windows PC. The dashboard backend, market
  refresh, and serial Kronos scans run on `elite-g6`. Recorded the cutover
  sequence in `deploy/MIGRATION_PLAN.md` and adjusted the deployment notes.
- The browser will use the server dashboard through a private Tailscale Serve
  HTTPS address, with an SSH tunnel as fallback. The PC does not need to run
  refresh or scan scripts or hold a synchronized data copy. The server must
  stay online independently so data is ready before the laptop starts.
- File access should appear as a Samba folder in Windows File Explorer over
  Tailscale. The project share starts read-only, with any upload folder kept
  separate from live data.
- Server service state was not checked because its independent network
  connection is parked. The deployment code and related changes are still
  uncommitted in this PC checkout.
- Prepared a server storage example and a read-only Samba share example.
  Corrected refresh-to-Kronos handoff to queue only completed sessions with
  new prices and fixed a SQLite connection leak in enqueue. Three queue tests
  and syntax checks passed; the broader pytest suite is blocked by the PC
  virtual environment's missing Python executable.

## 2026-11-22 — Added deadline profit research (Task-006)

- Defined profit as buying at the next open and selling at the close of session
  `n` for a positive net return after 0.15% friction on each side. Kronos now
  records a separate fraction of generated paths that finish profitable.
- For net +15% target and 30 sessions at eight paths, 362 historical outcomes
  passed data checks. On 116 later trades, 48.3% ended net positive; the 95%
  date-bootstrap range was 38.7–58.3%. Profit-path calibration matched the
  constant-rate Brier baseline at 0.2498 and failed the 5% improvement gate.
- The tab shows this cohort frequency as a group benchmark. It leaves each
  stock's deadline-profit probability empty until a stock-specific model passes
  validation. The separate target-touch estimate remains unvalidated too.
- Next: evaluate a different predictor on later unseen dates; avoid tuning to
  the already inspected holdout or reading 48.3% as CRTO's probability.

## 2026-11-22 — Tested target likelihoods against history (Task-006)

- Added dated Nasdaq candidate selection, next-open target outcomes, a later-date
  holdout, date-bootstrap ranges, and a dashboard validation action for each
  exact target and scan configuration. Probabilities appear only if the
  predeclared Brier gate passes; a 50% display threshold can yield no picks.
- For net +15% within 30 trading sessions at eight paths, the corrected F:
  study has 363 usable observations, 236 training and 117 holdout across 12
  dates. Brier was 0.2510 versus a 0.2524 constant-rate baseline, short of the
  required 5% improvement. No stock-specific probability is qualified.
- Historical selection still uses today's ticker catalogue, so missing
  delisted names may bias outcomes. Next: inspect richer model features or a
  broader independent sample without tuning to this holdout, then validate on
  later unseen dates. Do not present raw path counts as probabilities.

## 2026-11-22 — Fresh F: Kronos run after refresh (Task-006)

- The first post-refresh default Nasdaq run completed on F: with 130 eligible
  histories. Nine of ten scored rows use 2026-11-20 candles; PTLE uses
  2026-11-19. QNCX led at 1/8 sampled paths for +25% within 30 sessions; the
  other nine scored 0/8, including CRTO. Scores remain raw model path fractions
  and are too coarse to treat as probabilities.

## 2026-11-22 — Added visible market refresh percentage

- Added a percentage badge inside the dashboard's overall progress bar.
  Verified against the live F: refresh: the bar displayed 40% for an API
  progress value of 39.8%. The original job continued; CRTO's F: file had
  advanced to 2026-11-20 during the refresh.
- New dashboard tabs now reconnect to an active market refresh and show its
  percentage and ticker count without starting another job. A live browser
  check displayed 41% and 2,489/5,146 symbols with no page errors.

## 2026-11-22 — Added Kronos trend gauge (Task-006)

- Replaced the plain 20-session return cell with a fixed-scale trend bar and
  the exact return label. Pullback remains visible in the adjacent drawdown
  column; the gauge is a price-history measure, not a model probability.
- Verified the live dashboard showed 10 gauges, including CRTO at +17.2%,
  with no browser page errors. Older runs without trend data display a dash.

## 2026-11-22 — Added activity and risk filters to Kronos (Task-006)

- Added controls for recent volume relative to a 55-session baseline and a
  20-session close-to-close drawdown cap. The candidate scan now prioritizes
  activity among fresh, liquid histories; the table shows volume ratio,
  drawdown, turnover, and range beside the unchanged Kronos path score.
- Added a positive 20-session return threshold and required the latest close
  above its 20-session average. AXTI's F: snapshot had a -19.24% 20-session
  return and closed below that average, so it fails the new trend rule.
- Added a minimum median daily range control so unusual volume in a nearly
  motionless symbol does not dominate the candidate list.
- The new defaults retained 252 eligible Nasdaq histories on F: (latest
  2026-11-13). A two-stock CUDA smoke run on the temporary local cache passed.
  Focused candidate and dashboard tests passed (4); Ruff and JavaScript syntax
  checks passed. Restarted the dashboard server and verified the new controls
  and API fields are served on port 5000.
- After the server restart, a new run attempt did not reach the server,
  possibly because the browser still had the old form. The API now supplies
  defaults for the new activity and trend fields; its test
  passed and the server was restarted. A replacement default F: run completed:
  CRTO and EDHL tied first at 1/8 raw paths each for the +25% / 30-session
  target; the other eight scored 0/8. AXTI was excluded. This is not a
  calibrated probability, and F: candles still end on 2026-11-13.
- A follow-up CRTO check used the newer repository candles through 2026-11-20.
  CRTO remained above its 20-session average (17.87 vs 16.42), with a +20.09%
  20-session return and a close 16.88% below the recent intraday high. A
  separate eight-path +25% / 30-session score was again 1/8; these path
  fractions are too coarse to interpret as probabilities.

## 2026-11-22 — Automatic stock discovery in Kronos tab (Task-006)

- Replaced ticker entry with market, scan size, minimum turnover, and minimum
  price controls. The tab scans local catalogues and candles, keeps fresh
  liquid histories, chooses the highest median 20-session daily ranges, and
  asks Kronos to rank that bounded subset. DSLX comparison defaults to off.
- Added a stop button. A real three-stock Nasdaq scan selected AXTI, CHRN,
  and AEHR from 640 eligible local histories and scored them on CUDA. Raw
  path scores remain uncalibrated and are displayed as such.
- The Kingston F: store returned, so `config/paths.local.json` was switched
  back to external mode. Its Nasdaq histories currently end on 2026-11-13;
  the temporary repository cache reached 2026-11-20. Refresh F: prices before
  interpreting new Kronos rankings as current.
- Focused candidate and API tests plus dashboard API, JS, and Playwright suites
  passed (106 passed, 3 skipped). The browser script passed `node --check`,
  and the new Python files passed Ruff and Black checks.

## 2026-11-22 — Added Kronos Research tab (Task-006)

- Added a dashboard tab for local tickers, configurable net profit
  target, 1–60 trading sessions, 1–32 sampled paths, and an optional DSLX file.
  Jobs run in a separate process; the tab polls progress and displays ranked
  raw path scores, DSLX matches, saved runs, and CSV downloads.
- The API validates ticker and DSLX names, checks local history, bounds the
  workload, and keeps output under `data/kronos/dashboard-runs`. The tab never
  presents raw path fractions as calibrated investment probabilities.
- Verified a real AAPL API run through status, results, and download; a browser
  run with NVDA rendered the new result with no page errors. Focused Kronos API
  tests passed (3); dashboard JS/API tests passed (94, 1 skipped); dashboard
  Playwright tests passed (8, 2 skipped). Added a local `.hidden` style fallback
  so tab visibility works while utility CSS loads.
- Resume: open `.\run.ps1` and select **Kronos Research**. The probability gate
  remains closed pending broader, later validation.

## 2026-11-21 — Kronos usage handoff (Task-006)

- The research CLI is `scripts/kronos_target_research.py`. From the repository
  root, run `score` with explicit `--tickers`, `--paths 16`, and a fresh
  `--output data/kronos/<run-name>` directory. The default target is a net 25%
  gain within 30 trading sessions; change it with `--profit-pct` and `--days`.
- Optionally pass `--dslx strategies/dslx/simple_green.dslx` to record a DSLX
  match flag alongside each score. Read the ranking in the output directory's
  `observations.csv`; `summary.json` records the run settings. The tool runs
  locally on the NVIDIA GPU when available.
- The latest saved example is `data/kronos/latest-20-raw-20261120`. Raw path
  scores are not calibrated probabilities, and the pilot failed its probability
  gate. Task-006 remains active.
- Resume on 2026-11-22: review the CLI and saved pilot results, then plan a
  broader, later validation sample before any live screener integration.

## 2026-11-20 — Kronos pilot holdout (Task-006)

- Completed a 400-observation pilot on 20 selected Nasdaq stocks, 20 signal
  dates each, 16 independent paths, and the net +25% within 30 sessions target.
  The time split kept 260 training observations whose labels ended before the
  120-observation, six-date holdout began.
- Holdout: 28/120 target hits (23.3%). Deterministic Kronos top five: 14/30
  (46.7%); `simple_green`: 14/53 (26.4%); Kronos top five inside those matches:
  10/27 (37.0%). The top-five rate fell to 1/10 on the last two holdout dates.
- The raw path score Brier was 0.2030. Calibration improved it to 0.1714 versus
  0.1792 for a constant-rate baseline, only a 4.4% improvement. The predefined
  5% gate failed, so the CLI does not expose calibrated live probabilities.
- A latest-date 20-stock research watchlist was saved under
  `data/kronos/latest-20-raw-20261120`. Nine stocks tied at a raw score of 1.0;
  no score is presented as a real-world probability. Next: a broader and later
  validation sample, then revisit calibration and live integration.

## 2026-11-20 — Started Kronos target research (Task-006)

- Added a local research CLI for configurable net target and trading-day
  horizon, seeded model path scoring, next-open historical labels, optional DSLX
  comparison, and a time-separated calibration check.
- Verified syntax and Ruff, a two-session AAPL backtest, a 30-session AAPL/MSFT
  backtest, and a three-stock latest ranking. The latest four-path scores were
  NVDA 1.0, AAPL 0.0, and MSFT 0.0; these are uncalibrated smoke results.
- Switched to separate batch members for independent paths because Kronos
  averages `sample_count` paths. Replaced CPU PyTorch with CUDA PyTorch 2.9.1;
  the NVIDIA RTX 4050 loaded successfully, and a 16-path, 30-session NVDA run
  completed in about eight seconds including model startup.
- Next: run a much broader historical sample before treating any score as a
  probability or connecting it to the screener.

## 2026-11-20 — Installed Kronos Small locally

- Cloned the official `shiyu-coder/Kronos` source at commit
  `67b630e67f6a18c9e9be918d9b4337c960db1e9a` into `data/kronos/source`.
- Installed PyTorch (later upgraded to CUDA 2.9.1), `einops` 0.8.1,
  `huggingface_hub` 0.33.1, and `safetensors` 0.6.2 into the project `.venv`.
  Downloaded the official
  `NeoQuasar/Kronos-small` and `NeoQuasar/Kronos-Tokenizer-base` weights into
  `data/kronos/models`.
- Loaded both local weights on CPU and completed a one-step synthetic OHLCV
  forecast. The model is installed for research, with no screener integration yet.

## 2026-11-08 — Repaired screening backend startup

- The dashboard launcher failed after Uvicorn's reload supervisor started:
  Windows denied its child-process creation with `WinError 5`. The project venv
  uses LibreOffice's Python 3.12 runtime; the backend imports successfully.
- Removed auto-reload from `scripts/run_dashboard.ps1` so screening starts in a
  single process. Restart the launcher after code or strategy changes.
- Verified `./run.ps1 -Screener` reaches application startup and the Screener URL
  returns HTTP 200. The server was left running on port 5000.
- Next: open the Screener tab and resume Task-003 or Task-004 when ready.

## 2026-11-08 — Started the work diary

- Added this diary and linked it to `tasks.md` for ongoing handoffs.
- As last recorded in `tasks.md`, Task-003 and Task-004 are active. Task-003
  awaits a scheduled-task installer rerun and a check that the installed task
  starts in `refreshing:nasdaq`. Task-004 awaits a successful live cycle and
  verification of its published CSV. These are recorded handoff points, not a
  fresh check of the running service.
- Next: resume the active task, record the outcome here, and update its state in
  `tasks.md` when its completion checks are met.
