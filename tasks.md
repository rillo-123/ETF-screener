<!-- Tasks document bounded, executable work with a concrete completion check.
They may implement part of an issue, perform maintenance, or change an
operational deployment without redefining the product requirements recorded in
issues.md. Task states: ⬜ queued; 🔄 active; ✅ complete; ⛔ blocked.
Record dated work, verification, and next resume points in diary.md, linking
entries to task IDs. Update task states here as completion checks change. -->

# Task-001: Limit the continuous runner to Nasdaq

**State:** ✅ Complete

## Objective

Reduce continuous refresh time by refreshing only the universe used by the
configured `nasdaq_compression_breakout` DSLX job.

## Changes

- Set `config/continuous_runner.json` to contain only `nasdaq` in `universes`.
- Keep the existing Nasdaq DSLX job and output locations unchanged.
- Restart the scheduled runner so the new configuration takes effect.
- Do not remove the Xetra or Sweden catalogues or their manual refresh paths;
  they are simply outside this continuous task.

## Completion checks

- The continuous-runner configuration validates successfully.
- The scheduled task is running with a newly started cycle.
- `data/continuous/status.json` reports `refreshing:nasdaq`.
- The canonical output remains `data/continuous/latest_matches.csv`.

**End of Task-001**


# Task-002: Create a branch for the data refresh service work

**State:** ✅ Complete

## Objective

Keep the data-refresh service work isolated on a dedicated feature branch
without discarding the existing worktree changes.

## Changes

- Created and switched to `feature/data-refresh-service` from the existing
  `feature/backtester-target-quality` checkpoint.
- Preserved all tracked and untracked worktree changes during the switch.

## Completion checks

- `git branch --show-current` reports `feature/data-refresh-service`.
- The pre-existing worktree changes remain present.

**End of Task-002**


# Task-003: Repair and accelerate the installed refresh service

**State:** 🔄 Active

## Objective

Make the installed background refresh use the current checkout and the same
Nasdaq-only incremental settings as the fast manual refresh path.

## Changes

- Keep the continuous-runner universe limited to Nasdaq.
- Repoint the Windows scheduled task from the retired OneDrive checkout to the
  current repository.
- Make the legacy Startup-folder worker invoke one configured runner cycle
  instead of independently refreshing Xetra, Sweden, and Nasdaq.
- Align documentation and automated checks with the Nasdaq-only default.

## Completion checks

- The continuous-runner configuration validates successfully.
- Focused Python and PowerShell contract tests pass.
- The scheduled task action points inside `C:\GitHub\ETF-screener`.
- A newly started task reports the `refreshing:nasdaq` phase.

## Progress

- Configuration validation, 15 focused Python tests, and 8 PowerShell contract
  tests pass. The Startup-folder script also parses successfully.
- A runner started directly from this checkout reported `refreshing:nasdaq` on
  2026-09-28. The local virtual environment was repointed to the available
  Python 3.12 runtime.
- The installer was corrected after a rerun from an Administrator session
  removed the old task and failed to resolve the existing Task Scheduler folder.
  The task is currently absent; the directly started runner remains active.
  Rerun the installer and start the task to finish the two installed-task checks.

**End of Task-003**

## Task-004

**State:** 🔄 Active

## Objective

Run the explicitly configured DSLX scripts after the Nasdaq refresh completes,
then publish the current-match CSV only when the full refresh and every DSLX job
succeed.

## Configuration and output

- Keep the ordered DSLX job list in `config/continuous_runner.json` under
  `dslx_jobs`; do not create a second configuration file.
- Run those jobs after the configured universe refresh, using each job's stated
  scan scope.
- Publish `data/continuous/latest_matches.csv` atomically with only matches from
  the newest entry date. A successful no-match cycle writes a header-only CSV.
- Preserve the previous CSV if any refresh symbol or DSLX job fails.

## Completion checks

- Configuration validation succeeds and focused continuous-runner tests pass.
- A live cycle completes with zero refresh and DSLX failures.
- The resulting CSV exists and contains only the newest entry date, or a header
  with no rows if the completed cycle has no matches.

## Progress

- The JSON job list, after-refresh DSLX execution, and atomic CSV publisher
  already exist in the continuous runner. Configuration validation and all 15
  focused runner tests pass against this checkout.
- The live Nasdaq cycle is still refreshing. Provider misses are recorded as
  symbol failures, so this cycle cannot publish a CSV unless it finishes with
  zero failures.

**End of Task-004**


## Task-005

**State:** ✅ Complete

## Objective

Provide a machine-readable index of important repository files.

## Changes

- Added `repo_index.json` at the repository root with project-relative paths,
  areas, and short descriptions for the main documentation, configuration,
  entry points, core modules, dashboard, automation, and tests.
- Linked the index from `README.md`.

## Completion checks

- The JSON parses, all indexed paths exist, and no path is duplicated.

**End of Task-005**


## Task-006

**State:** 🔄 Active

## Objective

Evaluate whether Kronos Small can rank stocks by the chance of a net gain of
`p` percent within `d` trading sessions, and whether DSLX improves that ranking.

## Progress

- Installed Kronos Small and its matching tokenizer; CUDA inference works.
- Added `scripts/kronos_target_research.py` for local OHLCV path scoring,
  next-open target outcomes, optional DSLX comparison, and time-split calibration.
- A 20-stock, 400-observation pilot covered January 2025 through July 2026.
  Its six-date holdout had a 23.3% target hit rate; the deterministic Kronos top
  five achieved 14/30 (46.7%). `simple_green` matched 53 observations at 26.4%,
  and Kronos's top five within those matches achieved 10/27 (37.0%).
- The calibrated Brier score was 0.1714 versus 0.1792 for a constant-rate
  baseline, a 4.4% improvement below the defined 5% gate. The last two holdout
  dates had only 1/10 top-five hits. Current scores remain uncalibrated.
- A latest-date 20-stock raw-score watchlist is saved under
  `data/kronos/latest-20-raw-20261120`; nine stocks tied at a score of 1.0.
- Added a Kronos Research dashboard tab with automatic local universe
  selection, bounded model jobs, adjustable market, liquidity and target
  controls, progress and stop actions, saved results, optional DSLX match
  flags, and CSV download. The tab labels model path fractions as raw scores
  and does not expose them as probabilities.
- Added volume activity and recent drawdown controls to the candidate filter;
  the Kronos score remains separate from those observable risk and liquidity
  measures.
- Added a positive 20-session trend requirement and adjustable return floor so
  declining stocks are excluded before Kronos scoring.
- Added a minimum recent daily range to keep the active-volume list focused on
  symbols whose prices are moving.
- Added a fixed-scale trend gauge beside the drawdown column so direction and
  pullback are readable without interpreting a raw model path fraction.
- Added a dashboard validation job that selects historical candidates using
  only each signal date's candles, checks the next-open net target, withholds
  probability estimates unless a later-date Brier gate passes, and displays
  the verdict for the exact chosen settings. A 50% likelihood threshold can
  return no picks.
- The +15% / 30-session / eight-path Nasdaq study used 363 complete outcomes;
  117 were on 12 later dates. Corrected Brier was 0.2510 versus 0.2524 for a
  constant-rate baseline, below the required 5% improvement. No calibrated
  stock-specific probability is currently available for these settings.
- Added a separate deadline-profit event: buy at the next open, sell at the
  close of session `n`, and require a positive return after two-sided friction.
  In the +15% / 30-session / eight-path study, 116 later trades had a 48.3%
  observed profit rate (95% date-bootstrap range 38.7–58.3%). Kronos's
  profit-path calibration had Brier 0.2498, equal to the constant baseline,
  so no stock-specific profit probability is qualified. The dashboard shows
  the cohort rate as a group benchmark and keeps individual cells blank.

## Completion checks

- Expand validation to more stocks and later dates before interpreting raw
  rankings as prospective investment probabilities.
- Check calibration against a constant-rate baseline and compare data-only,
  DSLX-only, and combined rankings on the same holdout dates.
- Report candidate probabilities only if calibration passes the holdout gate;
  otherwise report raw model scores with that limitation.

**End of Task-006**


## Task-007

**State:** 🔄 Active

## Objective

Prepare Nasdaq data before weekday evening screener use without launching a
full refresh at Windows logon. Keep the latest Friday session ready for flexible
weekend use.

## Progress

- Installed a 23:00 weekday wake task that does not catch up at the next logon.
- Removed the Startup refresh shortcut and disabled the idle refresh task.
- The evening worker now runs the configured DSLX screen once after a successful
  market refresh, preserving automatic match publishing.
- The older administrator-owned continuous runner was disabled and stopped in
  Administrator PowerShell. The in-progress database worker had also stopped;
  it was restarted at 11:22 on 2026-11-28 with keep-awake active.
- The evening launcher now continues after an abandoned refresh mutex, which
  previously made its waiting invocation fail when the old worker stopped.
- After the Sweden provider failures, selected Nasdaq alone in
  `config/logon-refresh.json` for scheduled and manual background refreshes.
- Stopped the all-market worker and started a Nasdaq-only worker at 12:04 on
  2026-11-28. Its first requests include provider misses for active Nasdaq
  symbols; a successful live batch is still needed to confirm the provider
  is responding normally.
- Stopped that worker after the no-data streak continued. The background worker
  now cancels a cycle after 12 consecutive no-data tickers, so a provider outage
  cannot consume the whole Nasdaq catalogue. The current session remains due.
- Automatic jobs now select Nasdaq alone, pace Yahoo requests at least two
  seconds apart, and attempt at most 100 tickers per batch. Successful symbols
  leave the queue; empty stale deltas count as failures rather than false
  successes. Incomplete batches do not mark the whole session checked or publish
  DSLX matches.
- Added an idle, AC-only, no-wake task that probes AAPL and ROKU every two hours
  and starts a bounded batch only after both show the latest eligible session.
- Probe attempts launched from the tool session returned no data for AAPL. A
  later user-run `get-big-stocks.ps1 -Live` fetched current 2026-11-27 Yahoo
  bars for all six large stocks, showing those tool-session failures did not
  establish a Yahoo outage. The two-hour task remains enabled; a requested
  Task Scheduler probe was queued pending Windows idle and has not yet logged
  a completed provider check.
- Started a one-time full Nasdaq catalogue pass through Windows Task Scheduler
  at 18:29 on 2026-11-28, with one worker, two-second request pacing, no-data
  circuit breaker, keep-awake, and low Task Scheduler priority. It finished at
  21:01 with 4,428 refreshed tickers, 31 no-data failures, and 26 previously
  deferred misses. The database has 4,786 of 5,146 tracked Nasdaq symbols at
  the Friday session; 360 remain older. The priority 400 has 395 Friday bars.
- Quarantined the 303 stale symbols that had returned intermediate bars but no
  Friday candle. Their saved histories remain intact, and they are deferred
  until the next eligible Nasdaq session on 2026-11-30. A missing current
  session alone cannot promote them to the blacklist. The other 57 stale
  symbols were already in the existing missing-data queue; their next retry
  was also set to the 2026-11-30 session. All 360 stale symbols are now deferred.
- Marked the fully attempted Friday session as checked after quarantining the
  remaining gaps, so weekend probes skip requests until the next eligible
  Nasdaq session. A probe dry run confirmed it exits before contacting Yahoo.

## Completion checks

- The old continuous runner is disabled and stopped. ✓
- The 23:00 task completes a full refresh and one DSLX screen, or logs a clear
  failure, on the next eligible weekday.

**End of Task-007**
