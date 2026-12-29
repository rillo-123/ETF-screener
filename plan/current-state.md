# Current state

- 2026-12-20 server migration preparation: the intended deployment runs the
  dashboard backend, market refresh, and serial Kronos scans on `elite-g6`.
  Private browser access through Tailscale Serve and a read-only Samba share
  over Tailscale remain planned. The refresh worker now marks
  completed market events, and the server queues Kronos only for completed
  refreshes with new prices. After a server reboot, key-based SSH works,
  Elite has an independent network route, and all three services are enabled
  and active with linger. A bounded Xetra ticker scan published successfully;
  24 focused tests passed on Elite. The next fresh market session remains
  unverified because Yahoo currently returns HTTP 429. Private browser access
  through Tailscale Serve was deferred by the user. The Windows evening
  refresh, full Nasdaq refresh, and recovery probe tasks were disabled at the
  user's request; two older ETF tasks were already disabled.

- -Summary

- Issue-023 is implemented: `etfs-continuous` validates a versioned config,
  performs non-overlapping refresh-and-DSLX cycles, publishes atomic
  newest-date CSV snapshots and bounded diagnostics, and serves them read-only
  through the dashboard with strategy/scope filters. The Windows Task Scheduler
  launcher uses the same portable runner.

- Issue-021 directly compared four independent positions of the single
  Heikin-Ashi compression candle relative to EMA-20(low): completely below,
  upper-wick intersection, body intersection, and the existing body-within-
  channel control. These are alternative setup geometries, not a required
  chronological journey, and their Swedish entry sets had zero overlap.
- With every other compression-breakout rule fixed and a +13%-within-30-session
  outcome, independent results were 0/1, 2/2, 1/4, and 5/10 respectively. The
  upper-wick case is interesting but its two successes are not evidence of
  superiority; both lacked enough history for normal traversal. No production
  strategy change is supported, so `ha_compression_breakout.dslx` remains at
  SHA-256 `f94c36bdefa22fb6900ec7e020fc3dce8f264eda27534c27bd30ba6b2c006745`.
- The Issue-021 run covered 753 Swedish tickers, but the local histories begin
  between 2024-05-03 and 2026-08-17. Results must be described as a short-cache
  exploratory comparison, not as five-year evidence. Canonical artifacts are
  under `data/research/issue021_compression_states_v2/`.
- Completed the DSLX target-quality and sliding-window Research milestone: complete entrystruct matching, causal observations, bounded match caching, persistent Backtester/Research settings, and DSLX-only active catalogue.
- Tightened ha_compression_breakout for Sweden with a 6% ATR floor and EMA-20 trend-fit gate; the five-year 15%-within-30-session Research traversal measured 14/24 completed hits (58.33%), explicitly treated as a small in-sample result.
- Hardened the milestone gate by updating archived-strategy fixtures, the expanded backtest-table browser assertion, deterministic screen contract testing, and explicit Ruff/mypy targets.
- Milestone verification passed: 460 unit tests with 2 intentional skips, 8 Playwright tests with 2 intentional skips, plus clean Ruff, mypy, Black, Vulture, and Bandit checks.

- Sliding-window Research can now start windows from a selected active DSLX
  file's complete `entrystruct`. Its final candle is `d0`; earlier named-candle
  references and named-universe liquidity gates are evaluated causally. The
  close-based target and restart rules remain the existing research rules. CSV
  rows record the selected file, and the dashboard shows complete-entrystruct
  match counts. The all-candles path remains available.
- The Backtester now has a dedicated target-quality experiment. Its defaults are
  R = 25% and N = 30 trading sessions. Every trigger starts an independent,
  potentially overlapping window with next-open entry and target-or-horizon
  exit. Complete misses count against the strategy; truncated future windows
  are unresolved and excluded.
- The headline quality value remains an interpretable target probability. A
  separate speed score rewards earlier hits; the UI also reports Wilson 95%
  confidence bounds, median hit day, hits/eligible, unresolved samples, and a
  per-strategy comparison table.
- The active backtester catalogue is DSLX-only. Legacy `.dsl` files are archived,
  and redundant, baseline-like, or over-specified DSLX experiments are retained
  under `strategies/archive/dslx` instead of generating live candidates. The
  active catalogue contains the baseline, two surviving strategies, and the new
  experimental two-candle `ha_compression_breakout` hypothesis.
- The frozen Nasdaq-400 DSLX target study now uses exactly 30 trading sessions,
  next-session actual-open entries, 0.15% friction per side, independent
  overlapping signals, and three-month block-bootstrap intervals. For entries
  from 2025 onward, `ha_breakout` reached +25% net in 374/1,385 complete windows
  (27.0%, descriptive block interval 19.5%–33.4%); `simple_green` reached
  15,931/77,028 (20.7%, 16.4%–25.1%). These are historical hit rates, not
  calibrated future probabilities or an out-of-sample validation.
- A second frozen run at
  `F:/ETF-screener-data/research/dslx-catalogue-v2-20260910` covers the compact
  catalogue and the new compression hypothesis. Its target report is
  `reference/dslx-catalogue-v2-target25-review.md`; this remains exploratory
  reuse of historical data, not a holdout result.
- DSLX exit predicates can now read `position.sessions_held`. Age 0 is the
  signal candle; the default next-open entry session is session 1, so
  `position.sessions_held >= 30` exits on the thirtieth trading session.
  Position-relative take-profit comparisons nested in a combined `||`/`&&`
  exit retain their explicit target fill price.
- The active compression strategy now requires an early upward close above the
  preceding compression close and EMA-20 Close, rather than waiting for a full
  range and EMA-20 High breakout. All milieu filters remain unchanged so the
  sensitivity change isolates confirmation depth.
- The frozen sensitivity run is
  `F:/ETF-screener-data/research/dslx-sensitive-v3-20260910`, with report
  `reference/dslx-sensitive-v3-target25-review.md`. The change nearly doubled
  full-history signals (10,717 to 20,140). Later complete windows increased from
  4,421 to 8,370 while the target rate declined from 24.8% to 22.8%, still above
  the 20.7% baseline but with overlapping uncertainty intervals.
- A live TTEK review exposed that relative volume expansion alone can pass when
  the preceding candle is abnormally quiet. The compression strategy now also
  requires current volume to meet or exceed its 20-session EMA; TTEK's current
  volume was only 55% of that baseline and is correctly excluded.
- The corrected frozen run is
  `F:/ETF-screener-data/research/dslx-volume-aware-v4-20260910`, with report
  `reference/dslx-volume-aware-v4-target25-review.md`. It produced 13,996
  full-history signals and 1,393/6,064 later target hits (23.0%, median hit day
  14), retaining more sensitivity than the first version while rejecting weak
  absolute-volume cases.

- Quality cleanup is complete. The fast optimization command is
  `./run.ps1 -Tests -Optimization`; it currently runs 26 focused regressions
  plus targeted Ruff, mypy, and Black checks in about 17 seconds.
- The warning-free unit checkpoint is 408 passed / 2 intentional skips, and
  the browser checkpoint is 7 passed / 2 intentional skips. Full-source Ruff,
  mypy, Black, Bandit, and Vulture checks are clean.
- The full runner uses absolute repository targets and collects coverage during
  its first unit pass, preventing machine-wide scans and eliminating the former
  duplicate 410-test coverage run.

- Structural DSLX dashboard scans now apply the focused Nasdaq vitality gate
  before loading or evaluating candles. The live `ha_red_to_green` candidate
  set fell from 4,260 generic undotted symbols to the intended 399 eligible
  focused Nasdaq stocks.
- Completed structural DSLX responses now use the existing request cache keyed
  by strategy text, scoped universe, market date, and database state. The
  selected-universe streaming path evaluates one 50-ticker chunk per program
  run instead of rebuilding program execution once per ticker.
- Live cold timing fell from 52.8 seconds for the erroneous 4,260-symbol run to
  18.0 seconds for the correct 399-symbol run. A scheduled startup refresh was
  actively changing the database during timing, so warm-cache latency is
  covered deterministically by regression rather than claimed from that run.
- Nasdaq vitality SQL is bounded to focused candidates when the list fits
  SQLite's bind limit. The repository checkpoint passes with 408 unit tests and
  7 Playwright tests; 2 tests in each group are intentionally skipped. The
  optional local-Parquet regression is skipped when its migrated fixture is absent.

- Kingston storage is active via ignored `config/paths.local.json`: canonical
  Parquet history and bounded caches use `F:/ETF-screener-data`; SQLite stays
  local at 823 MB. Verified 9,952 price copies and removed old local copies and
  derived caches, increasing C: free space from about 19 GB to 51 GB.
- All 400 focused Nasdaq histories are active (469,413 daily rows): 349 have
  five years; 51 have shorter provider history. Nasdaq picker has 400 stocks;
  normal query vitality checks currently allow 399 (BSP has 47 of 50 required
  sessions). Dashboard metadata now respects Nasdaq catalogue membership.
- Cache policy: 1 GiB logical bytes, 5,000 files, 14 days. Reads expire and
  writes trigger eviction. Price writes replace files atomically; missing USB
  storage produces a clear error. Startup/nightly refresh honors 1,830 days.
- Regression run: 101 passed, 3 existing skips; final catalogue/storage checks
  also passed (8 focused tests plus live configured dashboard/query checks).
  Details and operation instructions: `reference/storage-setup.md`.

- Reviewed the original 12 DSLX files and compared historical setups on the 42-ticker
  Sweden Finance list using actual next-open fills and point-in-time liquidity.
  Found two exact duplicate pairs. The short warmed-up history supports only
  exploratory assessments; see `reference/dslx-performance-review.md`.
- Identified existing synthetic same-row entry pricing and end-of-history
  liquidity filtering in the application backtester; no execution code changed.

- Split the dashboard JavaScript into 19 feature/support files and a 162-line
  startup entrypoint (previously about 9,000 lines). The template and tests use
  `dashboard/assets.py` for script order, with independent cache versions.
- Kept plain browser scripts and shared state for this first refactor; no build
  tooling was added. The feature map is in `static/js/dashboard/README.md`.
- Preserved all 331 named JavaScript function bodies, including pre-existing
  chart autoscale changes. Focused validation: 23 passed, 3 existing skips
  across Node, Chromium, and dashboard asset-serving checks.

- -Summary

- -Summary

- Completed cautious, cancellable Yahoo access with process-wide pacing, cooldown, and streamed DSLX matches from SQLite.
- Added provider-neutral market-data adapters while retaining Yahoo as the default, plus automatic background discovery and fetching of cache-missing symbols only.
- Fixed threaded SQLite ownership, Heikin-Ashi EMA chart alignment, logarithmic volume scaling, DSLX catalogue reload, and removal of the legacy Aggregated lane.
- Added strict, average, loose, and confirmed HA dip-finder strategies with expanded DSLX candle and EMA geometry.

- Reload now refreshes the DSLX catalogue as well as selected file contents;
  files added on disk become available without restarting the backend.
- `ha_dipfinder.dslx` scans for three green HA bodies above EMA 20 High, two
  descending red candles whose final lower wick touches EMA 20 Low, and a green
  recovery closing above the final red high. EMA 200 Close slope must stay
  positive across all six candles; entry is delayed until confirmation.
- The dashboard strategy catalogue now includes `ha_breakout_strict`,
  `ha_breakout_average`, and `ha_breakout_loose` as separate latest-candle
  variants, without replacing the experimental `ha_breakout_other` file.
- Heikin-Ashi charts calculate all source-aware EMA overlays from Heikin-Ashi
  OHLC, so visual EMA slopes match the values tested by DSLX strategies.
- Chart volume panes use logarithmic scaling, preserving visibility of normal
  sessions when one or two extreme volume spikes dominate the series.
- Incremental DSLX workers now own separate SQLite connections, preventing the
  cross-thread connection error observed during the Nasdaq scan.
- Structural DSLX charts use DSLX-native historical signals and dashboard
  charts no longer render the disabled legacy Aggregated lane.
- MOVE's sparse-looking volume is verified provider data rather than missing
  cache rows: its latest volume spike is over eight times its recent average.
- This repair checkpoint passes with 354 tests and 3 intentional skips.
- Historical data now enters through a provider-neutral protocol and factory.
  `ETF_SCREENER_MARKET_DATA_PROVIDER` selects `yahoo` (default) or `finnhub`
  without changing cache refresh, persistence, screening, or dashboard code.
- The Finnhub adapter now matches the incremental and cancellable Yahoo
  contract, normalizes its candles into the shared schema, paces requests, and
  explains authentication/plan failures. Finnhub currently documents stock
  candles as Premium access.
- Provider-refactor verification passes with 352 tests and 3 intentional skips,
  with Ruff clean across all source and tests.
- DSLX screens over the selected cached universe now stream match cards into
  the GUI as each ticker is evaluated. Users can inspect charts while the
  remaining Nasdaq symbols continue to trickle through in the background.
- Pressing Run no longer blocks on an automatic Yahoo refresh. Cached screening
  starts immediately; market refresh is a separate cancellable job.
- Yahoo downloads share a process-wide one-request-per-second gate, use at
  most two refresh workers, and enter exponential cooldown after rate-limit
  responses instead of retrying aggressively.
- The full cautious-streaming checkpoint passes with 346 tests and 3 intentional
  skips, plus clean Python lint and JavaScript syntax validation.
- Screener Stop now cancels backend work through per-run cancellation tokens;
  DSLX scans, backtests, control screens, and API market refreshes stop at safe
  checkpoints instead of continuing after the browser request is aborted.
- The dashboard launcher no longer starts a second uncancellable full-market
  refresh process, avoiding the overlapping Yahoo request burst seen during the
  Nasdaq live test.
- Structural DSLX patterns accept `any` as an unconstrained member that consumes
  exactly one real candle. It can repeat for fixed gaps, while `pass` remains a
  complete no-op exit structure that consumes no candle.
- DSLX two-EMA channels now accept independent source/period pairs through
  `ema(source, period, source, period)` and expose inclusive `.body_within` and
  `.candle_within` geometry predicates. The former ignores wick excursions;
  the latter requires the full high-to-low candle to fit in the EMA channel.
- EMA channels expose only the explicit `.body_within` and `.candle_within`
  geometry names; the ambiguous legacy `.contains` member is unavailable.
- Added price-normalized ATR filtering to the Heikin-Ashi breakout strategies so flatlining instruments are rejected.
- Made DSLX conjunction planning least-cost-first with lookback-aware ordering plus per-ticker source and indicator caches.
- Single-line candle geometry consistently uses entity-first intersection
  names: `.body_intersects`, `.upper_wick_intersects`, and
  `.lower_wick_intersects`; negative conditions use `!`.
- Added and live-tested ha_breakout_other.dslx as a consecutive setup-to-breakout strategy on Nasdaq.
- Reorganized the Screener interaction zone around strategy selection and a primary Run action, with collapsible preset management and one-click DSLX reload from disk.
- Verified the milestone with 314 passing unit tests and 7 passing Playwright browser tests; one unit test and two browser tests remain intentionally skipped.

- -Summary

- -Summary

- Market refresh now treats every populated ticker cache as authoritative and
  requests only the adaptive missing tail after its latest stored candle. The
  previous fixed 5–10-day overlap and short-cache full redownload are removed.
- DSLX now supports independently declared named candle objects and ordered
  `entrystruct` / `exitstruct` patterns. Struct order binds consecutive candles
  oldest-to-newest, with the final member at the scan endpoint.
- Named candle predicates can compare themselves with earlier members of their
  struct. Missing members, unknown names, duplicates, and forward references
  are rejected before execution.
- Structured patterns now run through screening, MatchList display provenance,
  and historical entry/exit backtesting. DSLX accepts only named candle objects
  plus ordered `entrystruct` / `exitstruct` patterns.
- Added canonical file-backed DSLX strategies with a single-pane editor, file list, load/save flow, and Screener selection.
- Made entry and exit explicit in DSLX, including a pass no-op exit, and added liquidity universe guards for robust ETF selection.
- Added historical DSLX entry/exit signal evaluation through the existing trade simulator so DSLX strategies can be backtested.

- -Summary

- Added explicit HA candle-color enforcement with Green only as the default, plus Red only and Any color options.
- Aligned HA condition EMA calculations and chart EMA overlays to the same Heikin-Ashi OHLC series, eliminating raw-price/HA comparison mismatches.
- Added bounded TA history warm-up based on the longest configured indicator period, including reliable EMA 200 support.
- Added regression tests for HA OHLC conditions, candle color, history warm-up, chart behavior, and dashboard integration.

## Event-stack timeline milestone — 2026-07-25

- The Screener timeline stack now supports explicit up/down event ordering, chronological slider constraints, relative event markers, active-row highlighting, and repeated Left/Right keyboard adjustment.
- The first event retains an absolute “days ago” position; subsequent events visually progress toward today while preserving their absolute readouts.
- This interaction is now suitable for composing and testing dip-confirmation sequences across larger universes such as Nasdaq.

- -Summary

- -Summary

- Added a Nasdaq-only vitality gate so source-selected scans now drop recent low-energy names before ranking them, using recent trading continuity, average close, share volume, and dollar-volume thresholds instead of only the raw listing universe.
- Wired that vitality filter through the Query scan path plus the Screener, Backtester, and Swarm scope resolution paths so Nasdaq behaves more like an actionable universe than a raw directory dump.
- Verified the vitality pass with `.\run.ps1 -Tests`; the full pytest and Playwright suite passed.

- Added a dedicated Nasdaq stock universe from the official Nasdaq Trader directory as `config/nasdaq.json`, filtered down to common-stock style listings so the GUI can scan a large but still practical U.S. universe instead of every listed instrument.
- Wired Nasdaq through the shared query and dashboard source model, including the top-bar source buttons, ticker-universe metadata, list-builder exchange filters, and refresh-path exchange routing.
- Treated large Nasdaq refreshes like Sweden for worker planning so manual top-ups are faster without forcing an always-on refresh model.
- Verified the Nasdaq expansion with `.\run.ps1 -Tests`; the full pytest and Playwright suite passed.

- Added a historical outcome-calibration layer to Query signal scans so current matches now carry sample size, prior success rate, failure rate, and a calibrated reliability score instead of relying only on raw heuristic rules.
- Built bounded historical event extraction from prior signal episodes inside each ticker history and used those outcomes to calibrate current trend_forming, trend_weakening, and downtrend_turnaround matches without future leakage into the present signal row.
- Updated the chart-overlay regression contract so Supertrend remains visible as shared context whenever the chart data includes it, and verified the full repo with .\run.ps1 -Tests.

- Kept the Screener chart's Supertrend overlay visible whenever the chart data includes it, even when the selected strategy only references EMA-based rules.
- Added a regression check so strategy-specific chart enrichment does not hide Supertrend from the normal drill-down view.

- Added a new Query signal preset, downtrend_turnaround, for actionable repair setups after a sustained prior decline rather than generic fresh uptrends.

- Made Query results more explorable by turning ticker cells into drill-down links that reuse the existing Screener chart view.

- Captured the next query milestone: add a signal_scan dataset on top of the shared query service instead of jumping straight to a free-form query language.
- Locked in the first two named query signals as trend_forming and trend_weakening, with explainable match output rather than ticker-only results.
- Kept the Query tab as the main human-facing surface for this work so signal exploration stays separate from Screener and Backtester flow.

- Added a shared ETFQueryService over Parquet history and cached shortlist artifacts, with dataset-aware query schemas for price history and shortlist snapshots.
- Added a new Query tab in the dashboard so direct data exploration stays separate from Screener and Backtester flow, including preview tables plus equivalent API and CLI call readouts.
- Added CLI support through etfs query and FastAPI support through /api/query/catalog and /api/query/run so GUI and terminal queries share the same backend service.
- Verified the query branch with .\run.ps1 -Tests; the full pytest and Playwright suite passed.

- Added a DSL-first strategy structure profiler and threaded its normalized scores through the backtest API, race payloads, and dashboard comparisons.
- Sanitized job-progress and backtest event payloads so NaN and infinity cannot break the browser progress surface.
- Split the root plan into a stable plan.md entrypoint plus companion files under plan/ and updated the workflow helpers to keep that structure current automatically.
- Verified the checkpoint with .\run.ps1 -Tests; the full pytest and Playwright dashboard suite passed.

- Stabilized the dashboard backtester for large saved-strategy runs, especially the `all_strategies=true` edge case.
- Added a bounded backtest worker plan in `src/ETF_screener/dashboard/app_fast.py` so strategy fan-out and per-strategy ticker workers stay capped instead of multiplying into too many concurrent subprocesses.
- Changed dashboard strategy evaluation in `src/ETF_screener/scripts/churn_strategies.py` to force thread-mode execution, which avoids the Windows `ProcessPoolExecutor` failure path for GUI-triggered DSL backtests.
- Added a fallback in `src/ETF_screener/backtester.py` so a broken process pool degrades into inline execution for the remaining tickers instead of aborting the whole run.
- Tightened regression coverage with new backtester, dashboard API, churn-strategy, and Playwright checks for the process-pool failure path and the all-strategies request shape.
- Cleared the remaining `mypy` failure from the June 2, 2026 test log by fixing the inline fallback return typing in `src/ETF_screener/backtester.py`.
- Verified with targeted `pytest`, `mypy`, `black --check`, and `ruff` runs; the live failure we traced in the old log was coming from a stale dashboard process still serving pre-patch code.
- Added a DSL-first strategy structure profiler in `src/ETF_screener/dsl_parser.py` that scores trend context, confirmation depth, trigger precision, exit discipline, risk control, and time discipline.
- The backtest APIs now return normalized strategy structure metadata, structure-score summaries, and axis catalogs for both single-strategy and matrix results.
- Job-progress and backtest event payloads are now sanitized into JSON-safe values so NaN and infinity do not leak into the browser.
- The Backtester UI now surfaces strategy-structure comparison visuals, sortable result tables, and live-row exclude controls.
- Browser, API, and Playwright coverage now exercises structure profiles, progress sanitization, editor-draft backtests, and the new table-sorting behavior.
- Added a new early-entry strategy, `supertrend_st_crossdown_ema50_slope_turnup.dsl`, that keeps `ema_200_slope > 0`, requires a recent Supertrend crossdown under `ema_50`, and triggers on `ema_50_slope_cross_up`.
- Verified the new strategy with parser and backtest smoke tests so the slope-turnup trigger fires on the intended bar.
- Collapsed the user-facing launcher scripts into a single root `run.ps1` frontend, moved the dashboard launcher implementation into `scripts/run_dashboard.ps1`, and redirected the other root `run_*.ps1` entrypoints into `scripts/`.
- Switched the dashboard to a local Three.js loader so the Swarm globe no longer depends on the CDN.
- Added swarm renderer diagnostics to the browser console and confirmed the earlier missing graticule was caused by Three.js not loading.
- The debug Swarm globe now renders visible sphere-hugging cap geometry instead of floating sprite markers, and the globe/graticule are visible in live testing.
- The milestone workflow now updates `plan.md` and `progress.md` before staging, committing, and pushing so the resume docs stay in lockstep with the final branch state.
- The database now has dedicated `etf_metadata` and `etf_shortlist_artifacts` tables for persisted shortlist state.
- `src/ETF_screener/shortlist_engine.py` now builds a reusable shortlist snapshot from cached parquet first, DB fallback second, and analyzes the universe in parallel threads.
- The shortlist engine scores each ticker across product, exposure, and technical state, then persists `Buy` / `Watch` / `Skip` artifacts with reason strings and score components.
- The dashboard now exposes `/api/shortlist` as a cache-first read API that only rebuilds when the market data is newer or `refresh=true` is requested.
- The dashboard now has a dedicated `Shortlist` tab that consumes the cached shortlist API and routes card clicks into the existing chart drill-down.
- The database now also has a persisted `swarm_world_artifacts` table so exploratory layout state can be reused instead of recalculated on every tab open.
- `src/ETF_screener/swarm_world.py` now projects shortlist artifacts into a stable rectangular grid with per-ticker energy, row/column, radius, and coordinates.
- The dashboard now exposes `/api/swarm-world` and a fourth `Swarm` tab that renders cached real ticker nodes on the charged sphere.
- The Swarm tab now has a replayable timeline slider with play, stop, and restart controls.
- The Swarm Play path now loads the world if needed, rebuilds agents after an ended run, and reliably starts the animation loop from one entrypoint.
- Swarm agents currently start from random alternating real nodes, capped at 5,000 agents, and carry mutable fast/slow EMA, RSI, spawn-limit, mutation-rate, jump-cost, exploration, metabolism, and speed traits.
- Swarm ticker and agent energy now start from a neutral `10000` baseline, agents gain or lose energy from the current timeline step, spend energy to jump, split when above their mutable spawn limit, and die below zero.
- Ticker nodes persist with a visible wealth floor; tickers should only disappear if an explicit delisting or inactive-ticker model is added.
- The Swarm side panel now exposes a selected-agent inspector so the active genome can be read while the simulation runs.
- Swarm jump decisions now use learned ticker memory, exploration, jump cost, behavior DNA, and global investor-like screening over all real tickers.
- Swarm now starts with more than a thousand agents and records completed agents so the end of a run can show the ten most profitable genomes.
- The Swarm world now uses an auto-fit square-ish grid for logical neighborhood coordinates, while rendering only real tickers on the spherical map.
- The Swarm tab now describes agent knowledge as a global ticker scan; the old local sense knob has been removed from the GUI.
- The Swarm tab now starts in a lighter browser-safe density mode: agents per alternating node defaults to `20`, with the hard `5000` ceiling still reachable at high slider values.
- Tickers and agents now use different canvas marks: tickers stay as round nodes, while agents draw as directional wedge markers with small energy bars.
- The repo-local vulture quality gate now has a whitelist file for deliberate FastAPI and helper entrypoints, and the nested Windows PowerShell test runner was adjusted to avoid Unicode parsing issues.
- The test quality gate now lives under `scripts/run_all_tests.ps1` and is launched from the root `run.ps1 -Tests` frontend, with `vulture` still included in the default pass.
- The Plotly ribbon chart now uses a slimmer shared left margin so the main graph sits farther left with less dead space.
- The repo now has a milestone workflow wrapper, `workflow_milestone.ps1`, that runs the test suite, applies light auto-fixes when needed, and handles commit/push for the current branch.
- Agent motion now uses direct global jumps between real tickers based on each agent's DNA criteria.
- Swarm ticker balls are white or neutral, with radius proportional to `log10(simulated wealth)`; color no longer encodes simulated gain or loss or shortlist label.
- Globe zoom now uses a smaller ticker draw radius than projected map zoom so thousands of white ticker balls remain distinct instead of merging into a few blobs.
- Initial sphere placement now hashes ticker identity into the Fibonacci sphere seed and runs a short load-time relaxation pass so the first frame starts less clustered.
- The Swarm canvas now has a first charged-sphere projection prototype: cells get stable non-equatorial sphere positions, real ticker balls repel as wealth-scaled positive charges, and the camera projects the active region onto the rectangular canvas.
- The Swarm tab now has a `Zoom` knob; full zoom-out shows the charged world as a ball, while zoomed-in views show a rectangular projection with a stable non-polar camera anchor.
- Agents now render as smaller virus-like particles instead of wedge markers, while ticker balls render larger for better visibility.
- Market data storage now preserves yfinance dividend actions when available.
- The dashboard now exposes `/api/swarm-history`, a cache-only total-return history endpoint for Swarm tickers with close and dividend series.
- Swarm agent energy now uses real-return steps: price change plus dividend contribution minus a small annual inflation hurdle.
- Swarm agents now carry behavior DNA modules such as `ema_cross_up`, `ema_cross_down`, `rsi_low`, and `rsi_high`, with evolvable fast/slow EMA periods, thresholds, and stay or jump weights.
- Swarm hotlist DNA now includes human-readable investment rule interpretations so winning agents can be translated into behavior rules.
- Swarm timeline returns now use cached close-to-close history when available, falling back to neutral returns for missing or short histories.
- The Swarm top-agent panel now auto-saves the ten best agent DNA records as `config/swarm_agent_dna.json` using `swarm_agent_dna_v2` JSON.
- The dashboard browser code has been moved out of the Jinja template into static files served from `/static/js/dashboard.js` and `/static/js/browser-log-relay.js`.
- Dashboard inline handlers are explicitly exposed on `window`, and a Node-based JavaScript smoke test now verifies the Swarm tab switch path.
- The top header controls are now explicitly treated as Screener-only controls, and strategy selection no longer auto-runs the screener.
- The top bar now exposes a sticky `Exchange` selector plus a sticky user-defined `List` selector, while the old visible ticker selector has been tucked away for chart drill-down only.
- The list selector was simplified again: `All Tickers` was removed, leaving `My List` as the default visible choice plus `Edit My List...`.
- The list editor is now a lightweight modal instead of a blocking browser prompt, so editing a custom ticker list feels faster and less disruptive.
- The list builder is now checkbox-based, can filter by exchange and search inside the modal, and persists the resulting ticker array as JSON in `config/custom_ticker_list.json`.
- The custom list is now nameable: the modal includes a list-name field, and the saved JSON stores both `name` and `tickers`.
- The top bar now has an explicit `Scan Source` button group with `Xetra`, `Sweden`, `My List`, and `All Lists`, so the screener can target one source at a time without a separate exchange or list chooser pair or another dropdown.
- The list builder now includes a saved-list selector inside the modal, so `My List` works on the currently selected list while `All Lists` can scan the union of all saved lists.
- The scan-source control is visually emphasized as the main mode switch in the top bar, with stronger panel styling and state-aware color accents.
- The modal search now matches ticker, company name, issuer, asset class, and region, which makes terse Swedish tickers much easier to work with.
- The Swedish universe now has a dedicated `config/sweden.json` and `config/sweden.csv`, generated from the official Nasdaq Nordic Stockholm shares feed, so the exchange selector can use a broader Stockholm stock list instead of guessing from suffixes.
- The dashboard now exposes `/api/ticker-universe` as a cached metadata payload for the modal builder, so the browser can show the richer company labels without recomputing them on every open.
- Exchange detection for the builder now prefers backend metadata when it is available, which helps the Swedish filter stay accurate for non-obvious tickers.
- Screen and Backtest now both accept an explicit scan source plus the relevant filter inputs, so the visible top-bar controls can target `Xetra`, `Sweden`, the selected list, or the union of all lists directly.
- Dashboard startup is now passive so refreshes do not auto-launch a scan or backtest before the user clicks a control.
- The shortlist tab now supports explicit `All` / `Buy` / `Watch` / `Skip` filtering without refetching or recomputing the snapshot.
- The dashboard now exposes market freshness status plus a `Refresh Market Data` path that refreshes stale tickers in parallel and rebuilds the shortlist afterward.
- Market refresh now reuses existing local history and fetches only the missing delta plus an indicator warm-up window instead of re-downloading a full fixed history window for every stale ticker.
- The chart drill-down now uses the same incremental ticker refresh path, so opening a stale chart tops up that ticker instead of forcing a full-history refill.
- The chart drill-down now also plots the strategy-referenced TA curves themselves, not just the price overlay subset, so EMA, RSI, MACD, TSI, stochastic, slope, and volume-derived lines can appear in dedicated panels when the DSL uses them.
- The chart drill-down now keeps the aggregated buy and sell lane on its own subplot row instead of accidentally overwriting the last ribbon row, so trigger and aggregated labels no longer stack on top of each other.
- Repeated identical screen and backtest requests now have request-level result caches keyed by strategy text, filters, source scope, and latest market date, so consecutive GUI runs can return immediately instead of replaying the whole worker pool.
- The repo has now been checked with `vulture`; the only remaining findings are mostly intentional FastAPI and utility false positives, plus a handful of legacy helper surfaces.
- Market freshness now uses a stricter active-universe view: blacklisted or inactive tickers are ignored, missing or stale active tickers make the cache status stale, and a manual dashboard refresh tops up all active tickers with incremental fetches.
- Chart drill-down now treats anything older than today's local date as stale so opened charts attempt to use the newest available daily bars.
- The dashboard now caches the expensive screen-universe query and the home-page ticker list by latest market date so repeat reads stop rescanning `etf_data` on every request.
- The strategy evaluation helpers now reuse the same latest-market-date ticker cache, so the backtest and browser paths avoid repeating the same full ticker scan.
- `src/ETF_screener/backtester.py` now uses a process-safe scripted worker path plus a lower-overhead simulation loop so parallel backtests spend less time in pandas indexing.
- `src/ETF_screener/backtester.py` now also caches completed scripted backtest results by ticker, strategy hash, day count, and latest ticker date so repeat runs can skip both strategy evaluation and the simulation loop.
- The dashboard now exposes `/api/job-progress` and the global progress bar polls the backend so long-running Screen, Backtest, and Market Refresh jobs show actual server state instead of pure UI estimates.
- The top nav progress area still uses two bars: a context bar for the active task and a global bar for broader dashboard state, but the global bar is now backend-driven.
- The screen and backtest routes now run their heavy compute work off the event loop so the browser can keep polling progress while the terminal log continues to advance.
- Screen and Backtest also reattach the poller after a market-data top-up so the progress bar does not disappear between the refresh phase and the main job.
- The Screener and Backtester now both use the correct progress job names in the frontend, so the poller reads the matching backend state instead of silently ignoring it.
- The top-bar now has a sticky exchange selector with an `All / Xetra / Sweden` filter, and the ticker selector remembers both the chosen exchange and ticker across rerenders.
- Regression coverage now exists for shortlist artifact ranking, snapshot reuse, and the shortlist API contract.
- `plan.md` and `progress.md` are now the repo-tracked resume surface for future work turns.
