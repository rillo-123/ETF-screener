<!-- Issues document durable product, research, or architecture problems and
their acceptance criteria. Bounded operational work belongs in tasks.md.
Issue states: ✅ complete; ⬜ pending. Structured = requirements written;
Implemented = change exists; Tested = relevant automated tests pass;
Verified = acceptance criteria reviewed against the finished behavior.
Each issue ends with a matching **End of Issue-XXX** statement. -->

# Issue-001: Refine the sliding-window parameter search

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Create a sliding-window analysis that finds historical starting conditions which
reach a configurable profit target `P` within a configurable maximum of `D`
trading sessions. Export the indicator state from the start of every successful
window so it can be used to identify useful strategy parameters.

## Proposed algorithm

For each ticker, process candles in chronological order:

1. Start a window at candle `d0` and record its closing price as `start_close`.
2. Move forward one trading session at a time (`d1`, `d2`, ...).
3. At each candle `dn`, calculate the close-to-close return:

   `profit_pct = ((dn.close / d0.close) - 1) * 100`

4. Stop the window when either:

   - `profit_pct >= P`, or
   - `D` trading sessions have been evaluated without reaching the target.

5. If the target is reached within `D` sessions:

   - Save the window as a successful sample.
   - Give it a stable name based on the ticker and start/end dates.
   - Export the following values as they were on `d0`:
     - `rsi(21).slope`
     - `ema(20).slope`
     - `ema(50).slope`
     - `ema(200).slope`

6. If the target is not reached:

   - Find `dmin`, the candle with the lowest close among `d1...dD`.
   - Discard the failed window; do not export it as a successful sample.
   - Restart the analysis from `dmin`.

`dmin` excludes `d0`, which guarantees that the scan always moves forward.
If several candles share the same minimum close, use the earliest one.

## CSV output

Write one row per successful window with at least these columns:

- `window_name`
- `ticker`
- `start_date`
- `target_date`
- `start_close`
- `target_close`
- `profit_pct`
- `days_to_target`
- `rsi_21_slope`
- `ema_20_slope`
- `ema_50_slope`
- `ema_200_slope`

## Backtester-tab integration

Add this as a separate **Research** mode inside the existing Backtester tab.
It belongs there because it reuses the same historical data, ticker universe,
profit target, horizon, progress reporting, and result area, even though it does
not simulate a trading strategy.

The Backtester tab should clearly separate two modes:

- **Backtest**: the existing DSLX strategy and trade-performance workflow.
- **Sliding-window research**: the new parameter-discovery workflow described
  above.

In sliding-window research mode:

- Reuse the existing top-bar universe selector. The available choices should be
  `Xetra`, `Nasdaq`, `Sweden`, and the selected custom list.
- Reuse the existing profit-target input as `P`.
- Reuse the existing `Within trading days` input as the maximum window width
  `D`.
- Add a `Research history` control for choosing how far back each ticker may be
  scanned. Offer `1 year`, `3 years`, `5 years`, and `All available`, with
  `5 years` as the default. This limits eligible `d0` dates; older candles may
  still be loaded as indicator warm-up data.
- Do not require a DSLX strategy selection because every eligible candle is a
  possible `d0`.
- Show a dedicated `Run Research` button. Disable it while a run is active and
  change its label to `Researching...`; restore it when the run finishes or
  fails.
- Validate the controls before starting: a universe must be selected, `P` must
  be positive, `D` must be at least one trading session, and the selected
  research history must be valid.
- Reuse the dashboard progress system with two visible levels:
  - **Overall progress**: completed tickers out of the selected universe.
  - **Current phase**: loading data, calculating indicators, scanning windows,
    or preparing the CSV.
- Progress should be based on real backend work rather than an elapsed-time
  animation, and the final state must explicitly show completion or failure.
- Show a compact summary after completion: successful windows, tickers scanned,
  median days to target, and unresolved windows.
- Provide a `Download CSV` action for the detailed rows.
- Keep research results separate from the existing backtest charts, metrics,
  and tables so switching modes cannot mix the two result types.

## Requirements

- `P` and `D` must be configurable.
- Count `D` in trading sessions, not calendar days.
- Determine success from the daily close, not the intraday high.
- Calculate every exported indicator value strictly at `d0`; no future data may
  leak into the feature values.
- Process each ticker independently and in chronological order.
- Keep the existing Backtest mode and its behavior unchanged.
- Apply the history limit to possible start candles without removing the older
  warm-up candles needed for RSI 21 and EMA 200.
- Handle insufficient EMA/RSI warm-up history explicitly rather than silently
  writing misleading values.
- Add tests for target hits, failed-window `dmin` restarts, tied minimum closes,
  exact horizon boundaries, and end-of-history truncation.

## Implementation decisions

- After a successful window, the next scan starts on the candle following the
  target candle so successful windows do not share their boundary candle.
- A truncated final window is counted as unresolved and is not exported as a
  successful sample.
- CSV files are written to `data/research` with timestamped names and exposed
  through the dashboard's guarded `Download CSV` action.

## Verification

Reviewed the finished traversal, API, and browser behavior against the stated
requirements. Focused tests cover close-based target hits, failed-window
`dmin` restarts, tied minima, exact horizon boundaries, truncated final
windows, causal start-day features, input validation, separate Research-mode
rendering, and guarded CSV downloads.


**End of Issue-001**

# Issue-002: Live research counters and reusable calculation cache

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Make sliding-window research easier to follow while it is running and speed up
subsequent runs over the same market data, especially when only the profit
target `P`, maximum window width `D`, or research-history range changes.

## Live feedback

Show clearly visible counters while research is running:

- **Windows completed**: all resolved windows processed so far, including both
  successful target hits and complete misses.
- **Hits**: completed windows that reached `P` within `D` trading sessions.
- **Hit rate**: `hits / windows_completed * 100`, shown when at least one window
  has completed.
- **Tickers completed**: completed tickers out of the selected universe.

Update these counters from real backend progress events during the run rather
than estimating them in the browser. Keep the final values visible in the
result summary after completion. Unresolved end-of-history windows remain a
separate counter and do not count as completed windows.

## Reusable cache

Cache the expensive work that does not depend on `P` or `D`:

- Loaded, chronologically normalized OHLC history for each ticker.
- Causal `rsi(21).slope`, `ema(20).slope`, `ema(50).slope`, and
  `ema(200).slope` series.

Changing the target, window width, or history range should reuse these prepared
per-ticker frames and rerun only the comparatively cheap sliding-window scan.
Do not reuse final window outcomes across different parameter values because
the success/failure restart path itself can change.

## Cache rules

- Key cached data by ticker and the underlying market-data state, including its
  latest stored date or an equivalent database revision marker.
- Invalidate a ticker automatically when its stored history changes.
- Bound the cache by size or entry count so repeated universe runs cannot grow
  memory without limit.
- Keep cached frames isolated from callers so one run cannot mutate data used by
  another run.
- Report whether a run used cached prepared data, including cache hits and
  misses, in the completed result summary.
- An in-process cache is sufficient for this issue; persistence across dashboard
  restarts is not required.

## Acceptance criteria

- Live window, hit, hit-rate, and ticker counters visibly advance during a run.
- Final counters match the generated CSV and backend summary.
- A second run over unchanged data with different `P`, `D`, or history settings
  reuses prepared ticker frames.
- Refreshing or extending a ticker's market data prevents reuse of its stale
  cached frame.
- Existing progress bars, CSV output, and Backtest mode continue to work.
- Tests cover counter semantics, cache reuse, cache invalidation, and bounded
  eviction.

## Verification

Reviewed the live progress payload, final summary, CSV reconciliation, and
prepared-frame cache behavior. Focused tests confirm authoritative counters,
reuse across parameter changes, invalidation after same-date data correction,
copy isolation, and least-recently-used eviction.


**End of Issue-002**

# Issue-003: Success-to-failure quotient

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Add a clearly labeled percentage showing how many successful sliding windows
there are relative to failed windows.

## Calculation

Calculate the success-to-failure quotient as:

`success_failure_quotient_pct = successful_windows / failed_windows * 100`

This is different from the conventional hit rate already specified in
Issue-002:

`hit_rate_pct = successful_windows / (successful_windows + failed_windows) * 100`

For example, 40 successful and 60 failed windows produce:

- Hit rate: `40%`
- Success/failure quotient: `66.67%`

## Display

- Show the quotient as a clearly visible summary card in sliding-window
  research mode.
- Update it during a run whenever the success or failure counters change.
- Keep the final value visible after completion.
- Label it **Success / Failures** and provide a tooltip containing the formula.

## Edge cases

- Exclude unresolved windows from both sides of the calculation.
- If there are successes but no failures, display `No failures` instead of
  dividing by zero.
- If neither successful nor failed windows exist, display an em dash (`—`).
- Round finite percentage values to two decimal places.

## Acceptance criteria

- Live and final values use the backend success and failure counters.
- The quotient is not mislabeled as hit rate or probability.
- Tests cover normal values, zero failures, no resolved windows, and unresolved
  windows.

## Verification

Reviewed the backend calculation and browser label against the acceptance
criteria. Focused tests confirm finite quotients, `No failures`, the empty
resolved-window state, exclusion of unresolved windows, and separation from
the conventional hit-rate value.


**End of Issue-003**

# Issue-004: Export labeled successes and failures for pattern discovery

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Make the sliding-window CSV suitable for finding indicator patterns that
distinguish successful setups from unsuccessful ones. Successful windows alone
show what winners look like, but cannot establish whether those traits are more
common among winners than failures.

## Dataset changes

Export one row for every resolved window, including complete failures. Every row
contains the same causal indicator slopes from `d0` and these outcome fields:

- `outcome`: `success` or `failure`
- `target_hit`: `1` for success and `0` for failure
- `window_end_date`: target date for a success or horizon date for a failure
- `end_close`: close on the window's final evaluated candle
- `profit_pct`: close-to-close return at termination
- `maximum_profit_pct`: greatest close-based return reached during the window
- `maximum_drawdown_pct`: worst close-based return reached during the window
- `days_to_target`: trading sessions to success, blank for a failure

The existing ticker, dates, starting close, and RSI/EMA slope fields remain.
Unresolved end-of-history windows are counted but are not labeled as failures or
included in the training dataset.

## Dashboard changes

- Rename the preview to **Resolved-window preview**.
- Show both outcomes with clear success/failure styling.
- Preview the end return, maximum gain, maximum drawdown, and days to target.
- Keep the full labeled dataset available through `Download CSV`.

## Acceptance criteria

- The number of exported rows equals `windows_completed`.
- The number of rows where `target_hit = 1` equals the displayed hit count.
- Successes and failures use identical point-in-time `d0` feature calculations.
- Maximum gain and drawdown use only candles inside that window and do not inspect
  candles after termination.
- Tests cover labeled failure export and its path metrics.

## Verification

Reviewed exported rows and preview behavior for both outcomes. Focused tests
confirm row/count reconciliation, identical point-in-time start features,
failure labels, and path metrics bounded to each resolved window.

**End of Issue-004**

# Issue-005: Causal and scale-independent trend measurements

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Replace the research dataset's one-candle absolute EMA slope features with
measurements that are comparable between tickers and describe a trend over
multiple sessions. Reuse the existing DSLX slope semantics where appropriate
and add a trailing regression measurement for trend consistency.

## Existing DSLX behavior

The code currently exposes two different concepts:

- `ema(200).slope` is a legacy one-candle absolute change:
  `EMA[t] - EMA[t-1]`. It depends on the ticker's price scale and is unsuitable
  as the primary cross-ticker research feature.
- `slope(ema(200), 20)` uses the shared `normalized_slope` helper and returns:
  `100 * (EMA[t] / EMA[t-20] - 1) / 20`. It is causal, scale-independent, and
  expressed as average percentage change per trading session.

Keep both existing DSLX forms unchanged for backward compatibility. Stop using
the legacy one-candle absolute form as the primary research measurement.

## Research features

Add normalized endpoint slopes using the existing DSLX formula:

- EMA 20 over 5, 10, and 20 sessions.
- EMA 50 over 10 and 20 sessions.
- EMA 200 over 20 and 50 sessions.

For RSI 21, use absolute RSI-point change per session rather than percentage
change, because RSI is already a bounded oscillator and dividing by a low RSI
value can exaggerate the result:

- RSI 21 point slope over 5, 10, and 20 sessions.

Also add acceleration-style comparisons:

- EMA 20 normalized 5-session slope minus its 20-session slope.
- EMA 50 normalized 10-session slope minus its 20-session slope.
- RSI 21 5-session point slope minus its 20-session point slope.

## Trailing regression trend

Add a shared causal regression helper that fits all indicator observations from
`t-window` through `t`. For EMA values, fit:

`log(EMA) = intercept + beta * trading_session`

Expose:

- `slope_pct = 100 * (exp(beta) - 1)`, the fitted percentage trend per session.
- `r_squared`, describing how consistently the observations follow that trend.

Calculate regression slope and R² for:

- EMA 20 over 10 and 20 sessions.
- EMA 50 over 20 sessions.
- EMA 200 over 20 and 50 sessions.

Use only candles at or before `d0`. Do not use centered smoothing, future
candles, spline extrapolation, or a polynomial fit in this first version.

## DSLX integration

- Put the regression calculation in the shared slope module so research and
  DSLX cannot drift into different definitions.
- Add a DSLX form such as `trend(ema(20), 10).slope_pct` and
  `trend(ema(20), 10).r_squared`.
- Preserve `indicator.slope` and `slope(indicator, window)` exactly as they are.
- Document the difference between one-bar absolute slope, normalized endpoint
  slope, and fitted regression trend.

## Dataset and GUI

- Export the new normalized, regression, R², and acceleration fields for both
  successful and failed resolved windows.
- Retain the old one-bar fields temporarily with a `_legacy_1d` suffix so old
  and new runs can be compared without ambiguity.
- Group the GUI preview around the most useful normalized 10/20-session values;
  keep the full feature set in the CSV.
- Display slope values with no more than three decimal places in the GUI.

## Acceptance criteria

- Multiplying all prices by a constant does not change normalized or regression
  EMA slopes.
- Changing candles after `d0` does not change any `d0` feature.
- A flat EMA produces zero slope and a perfect or explicitly defined flat-fit
  consistency value.
- A known exponential EMA path produces the expected fitted percentage slope.
- Insufficient lookback history produces an explicit unavailable value rather
  than a fabricated zero.
- Existing DSLX strategies using either current slope form behave unchanged.
- Tests cover scale invariance, no look-ahead, flat data, known trends,
  insufficient history, and research/DSLX calculation parity.

## Verification

Reviewed the shared slope implementation, Research integration, and DSLX
integration. Focused tests confirm scale invariance, no look-ahead, the defined
flat-series fit, recovery of known exponential growth, unavailable values for
insufficient/invalid input, and parity with the shared regression helper.


**End of Issue-005**

# Issue-006: Visual pattern explorer for research results

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Make the sliding-window dataset understandable without manually inspecting the
CSV. Add visualizations that show whether one feature, or a combination of two
features, separates successful windows from failed windows.

The purpose is exploratory pattern discovery. The charts must make sample size
and the overall hit rate visible so random variation in a small group is not
mistaken for a useful signal.

## Location and workflow

Add a **Pattern explorer** below the resolved-window preview in the existing
Backtester → Sliding-window research view.

- Populate it automatically when a research run completes.
- Analyze the full resolved dataset, not only the first 100 preview rows.
- Keep the existing table and CSV download unchanged.
- Show a useful empty-state explanation when no resolved windows exist.

## Single-feature view

Provide a feature selector containing the new normalized EMA slopes, fitted
trend slopes, R² values, acceleration values, and RSI point slopes. Keep legacy
one-day slopes available but label them clearly as legacy.

For the selected feature, show:

1. An overlaid success/failure distribution using the same bins and normalized
   percentages for both outcomes.
2. A quantile-binned hit-rate chart. Each bin shows its observed hit rate,
   resolved-window count, and feature range.
3. A horizontal reference line for the overall hit rate.

Also display a compact numerical summary:

- Success median.
- Failure median.
- Median difference.
- Number of usable success and failure observations.

Do not replace missing or non-finite measurements with zero.

## Two-feature view

Allow the user to select an X feature and a Y feature. Show a quantile-binned
heatmap where:

- Cell color represents hit rate.
- Cell text or hover information shows successes, failures, total observations,
  hit rate, and both feature ranges.
- Cells below a minimum sample threshold are shown as insufficient data rather
  than given a strong color.
- The overall hit rate remains visible for comparison.

Use quantile bins so a few extreme values do not compress most observations
into one part of the chart. Collapse duplicate bin edges safely when a feature
has many identical values.

## Controls

- Single-feature selector.
- X- and Y-feature selectors for the heatmap.
- Quantile-bin count, initially 10 with a practical range of 4–20.
- Minimum observations per heatmap cell, initially 20.
- A clear indication of whether the current chart uses all resolved windows or
  has excluded rows because a selected feature was unavailable.

Changing chart controls must update the visualization without rerunning the
sliding-window sequence.

## Data and API behavior

- Calculate chart aggregates from the complete result set on the server; do not
  send every research row to the browser solely for graphing.
- Associate requests with the completed research export using a safe opaque run
  identifier or the already validated research-export filename.
- Only permit known research feature names; never accept an arbitrary CSV
  column or filesystem path from the client.
- Return compact Plotly-ready aggregates for the selected feature or feature
  pair.

## Interpretation guidance

Add a short note beside the charts:

> These charts describe historical association, not causation. A visually
> strong region with few observations may not repeat out of sample.

The first version should expose patterns rather than automatically declare a
winning rule. Strategy validation and train/test separation can be a later
issue once useful candidate regions have been found.

## Acceptance criteria

- Charts use successes and failures from the full labeled dataset.
- The distribution and binned chart update when the feature changes.
- The two-feature heatmap updates without rerunning the research.
- Counts in every chart reconcile with the source result after excluding only
  unavailable selected-feature values.
- Overall hit rate is shown alongside subgroup hit rates.
- Sparse heatmap cells are visibly marked as insufficient data.
- Missing values are excluded and reported, never converted to zero.
- Flat or duplicate-valued features do not crash quantile binning.
- Chart values and labels display no more than three decimal places.
- Tests cover aggregation correctness, missing values, duplicate bin edges,
  sparse cells, API feature validation, and browser chart updates.

## Verification

Reviewed the aggregate API and browser controls against the acceptance
criteria. Focused tests confirm full-export aggregation, missing-value
exclusion, count reconciliation, duplicate-value handling, sparse-cell state,
feature/path validation, and in-browser distribution, quantile, and heatmap
updates without rerunning Research.


**End of Issue-006**

# Issue-007: Visible issue lifecycle states

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Show each issue's progress through four independent stages: Structured,
Implemented, Tested, and Verified. Use green checkmarks for completed stages
and empty squares for stages still pending.

## State rules

- **Structured:** The issue has a goal and reviewable requirements.
- **Implemented:** The requested change exists in the repository.
- **Tested:** Relevant automated checks have passed.
- **Verified:** The completed behavior has been reviewed against the issue's
  acceptance criteria. Passing tests alone does not automatically mark this stage.

The earlier research issues have implementation and passing focused tests, but
their individual acceptance criteria have not been reviewed in this status pass.
Their Verified stage remains open. The Issue-007 document change was checked for
unique issue numbers, complete state lines, and consistent graphical signs.



**End of Issue-007**

# Issue-008: DSLX entrystruct-gated sliding-window research

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Let the Research view use the complete `entrystruct` in a selected active DSLX
file to choose the start candle `d0` for each sliding window. Keep the GUI profit target,
trading-session horizon, universe, history range, results, and CSV workflow.
The existing all-candles research option remains available.

## Behavior

- The chooser lists active `strategies/dslx/*.dslx` files; archived and legacy
  strategies cannot be selected.
- A selected file has one `entrystruct`. The whole ordered structure must match;
  `d0` is its final candle. Earlier named candles are bound to their own dates
  when later conditions refer to them. Individual candle conditions, including
  exit-only candles, cannot independently start research windows.
- Evaluate entry predicates on every eligible historical candle, regardless of
  a file's live `scan` setting. Use its regular or Heikin-Ashi candle style for
  the entry match, but use actual daily closes for window returns. Named-universe
  liquidity gates are evaluated at each `d0` from past and current candles.
- Only matched entry candles may start a window. After a success, resume at the
  first match after the target candle. After a complete miss, find `dmin` with
  the existing earliest-tie rule and resume at the first match on or after it.
- Keep the existing warm-up and unresolved-window rules. A ticker without the
  OHLCV fields required by DSLX is counted and skipped, rather than stopping
  the whole universe run.
- Record the selected file in each exported row and show the entry source and
  complete-entrystruct match count in the Research summary.

## Verification

Focused tests cover complete historical entrystruct matching, earlier-candle
references, restart and horizon behavior, missing OHLCV, file validation,
full CSV export, and the browser DSLX file chooser.

**End of Issue-008**

# Issue-009: Keep research entry semantics at the entrystruct level

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Correct Issue-008 so selecting a DSLX file means selecting its one complete
`entrystruct`, however many named candles it contains. Remove the added
individual candle chooser because a partial structure changes the strategy's
entry meaning.

## Acceptance criteria

- Research accepts either all eligible candles or one active DSLX file.
- A DSLX window starts only when the entire `entrystruct` matches, with `d0`
  on its final candle and all earlier references evaluated causally.
- The GUI, API, CSV, and tests no longer expose an individual-candle choice.
- Existing close-based target, horizon, restart, progress, and pattern-explorer
  behavior remain available.

**End of Issue-009**

# Issue-010: Show the selected entrystruct's values in research results

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

When Research uses an active DSLX file, include the values referenced by its
complete `entrystruct` in each resolved-window result. Keep the existing
research features so runs remain comparable.

## Behavior

- Inspect only predicates of candles named in the selected `entrystruct`, plus
  its optional `at` price. Exit-only candles do not add result columns.
- Add one stable column per referenced operand or component value, including
  numerical indicators, arithmetic values, candle attributes, and Boolean or
  colour conditions. Literals are part of labels rather than separate columns.
- Prefix fields with the entry candle name and include a date column for each
  named candle. Earlier named-candle references retain their own binding and
  are evaluated causally at the candle whose predicate mentions them.
- Show these columns in the resolved-window preview and full CSV. Use explicit
  blank values when an individual measurement is unavailable.
- All-candles research retains its existing columns.

## Acceptance criteria

- Success and failure rows contain the same entry columns.
- Earlier candle dates and values correspond to their own candles, rather than
  being replaced by `d0` values.
- CSV columns and preview headers identify both the candle and DSLX expression.
- A file with no resolved windows still exports the expected headers.
- Existing close-based window results and summary counters remain unchanged.

**End of Issue-010**

# Issue-011: Reuse an indexed set of historical entrystruct matches

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Find all complete-entrystruct matches for each ticker and chosen research
timespan once, then traverse that sorted match index for runs with different
profit targets or horizons. Avoid repeating the expensive DSLX scan when the
strategy and underlying candles have not changed.

## Design

- Keep a bounded in-process match index containing endpoint positions and the
  Issue-010 values observed at each complete entry match. A Parquet file is not
  required because the immediate use case is repeated runs in one dashboard
  session.
- Key each index by ticker, parsed DSLX strategy and universe definitions,
  actual OHLCV candles, and first eligible history candle. A same-date candle
  correction or strategy edit must invalidate the old match index.
- Keep matches in chronological order. After a success or failure, use the
  existing binary search to find the next eligible match while preserving the
  exact target, `dmin`, and end-of-history rules.
- Recompute outcomes for every `P` and `D`. Failure windows cannot simply be
  dropped: their lowest-close restart determines which later entries are
  visited, and failures remain part of the labeled dataset.
- Report entry-index cache hits and misses separately from prepared-frame
  cache hits and misses. Both caches should fit the 753-ticker Sweden universe
  without a same-order eviction cascade.

## Acceptance criteria

- A repeated run on unchanged strategy and candles reuses the match index, but
  a different target still produces its own window outcomes.
- Changing OHLCV on an existing date or changing DSLX semantics forces a fresh
  entry scan.
- Cached entry observations are isolated from callers and the index is bounded.
- Cached and uncached runs produce identical result rows and counters apart
  from cache statistics.
- The dashboard shows real entry-index cache use without changing Research's
  chronological traversal or CSV workflow.

## Verification

Focused database, DSLX, Research, API, and browser tests passed. A local
1,200-candle run of `ha_red_to_green` with nine entry matches took 0.791 seconds
on the first pass and 0.015 seconds with the match index reused. This measures
the local Research analysis, not market-data loading or refresh time.

**End of Issue-011**

# Issue-012: Tighten the compression breakout for Sweden

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

Make `strategies/dslx/ha_compression_breakout.dslx` stricter so it goes above
50% success rate. Use Sweden as the universe.

## Change

- Raised the breakout ATR/close floor from 1% to 6%.
- Required the 20-session EMA-20 log-trend fit to have R² of at least 0.92.

## Verification

The five-year Sweden Research traversal used the current 15% target and
30-trading-session horizon. It found 52 complete entry matches and resolved 24
visited windows: 14 successes and 10 failures, for a 58.33% historical hit
rate. Two windows were unresolved and excluded; median time to target was 8.5
trading days. This is an in-sample historical result from a small completed
sample, not an out-of-sample probability estimate.

**End of Issue-012**

# Issue-013: Review structured intentions and mark issue boundaries

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Turn each new free-text intention into a clear, reviewable issue before making
implementation changes. Show the structured issue to the user and wait for
explicit sign-off before implementation begins. Make issue boundaries
unambiguous by ending every issue with a standardized end statement.

## Workflow

1. Capture the user's free-text intention without implementing it.
2. Rewrite it as a structured issue with a goal, scope, and acceptance criteria.
3. Mark the issue as Structured while leaving Implemented, Tested, and Verified
   pending.
4. Present the structured version to the user for review.
5. Begin implementation only after the user explicitly signs off on the
   structured issue.
6. End every issue with a bold `End of Issue-XXX` statement, using the issue's
   zero-padded number.

If the user requests changes, revise the structured issue and present it again
for sign-off. Sign-off applies to the latest version only.

## Acceptance criteria

- A free-text intention is converted into a reviewable issue before code or
  configuration is changed.
- The structured issue states the intended outcome, scope, and observable
  completion conditions.
- The issue is visibly marked Structured while later lifecycle stages remain
  pending.
- The user is shown the complete structured issue and can request revisions.
- No implementation begins until the user explicitly approves the current
  structured version.
- Every existing and future issue ends with its matching `End of Issue-XXX`
  statement so adjacent issues are visually distinct.

**End of Issue-013**


# Issue-014: Follow an established trend with DSLX

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Add a separate DSLX strategy for joining an uptrend after it is already
established. This strategy should favor continuation over trying to identify
the original inflexion point, while leaving outcome and holding-period analysis
to the Research target and horizon controls.

## Strategy shape

- Create a new file under `strategies/dslx/`; do not replace or weaken the
  existing reversal and breakout strategies.
- Use the selected liquid universe and daily Heikin-Ashi candles, consistent
  with the current DSLX research workflow.
- Require evidence that the uptrend predates the entry signal. Use causal
  measures such as price and moving-average alignment, positive fitted trend
  slope, and trend consistency rather than a single green candle.
- Enter after a controlled pause or pullback followed by two consecutive
  confirmation candles with renewed positive price momentum. Avoid entries that
  depend on detecting the initial reversal or on a single rebound candle.
- Reject visibly weak, illiquid, or excessively extended candidates. Tune the
  concrete thresholds through the existing Research workflow instead of
  assuming that an arbitrary threshold is profitable.
- Keep `exitstruct { pass }`: the current sliding-window Research workflow uses
  the DSLX entry and independently evaluates its configured target and horizon.
  Do not imply that an unmeasured static exit rule has been validated.

## Constraints

- All entry and exit predicates must be supported by the current DSLX runtime.
- Signals must use only information available at the evaluated candle; no
  look-ahead data is permitted.
- Keep the strategy readable and explain the purpose of non-obvious conditions
  in comments.
- Treat Research results as historical evidence, not a guarantee of future
  returns.

## Acceptance criteria

- A new, valid DSLX file represents an established-trend continuation strategy.
- The entry requires multi-session evidence of an existing uptrend and two
  consecutive continuation candles; it does not merely duplicate an inflexion,
  initial breakout, or one-candle rebound strategy.
- The no-op exit makes the strategy's entry-only Research purpose explicit.
- The strategy parses, runs through the current DSLX screening and Research
  paths, and has focused automated coverage.
- Verification reports the chosen thresholds and historical Research results,
  including match count, resolved sample size, success/failure counts, hit rate,
  and holding-time information.
- Existing DSLX strategy files and their behavior remain unchanged.

## Implementation

- Added `strategies/dslx/ha_trend_continuation.dslx` without changing the
  existing strategy files.
- The pullback requires EMA-20 > EMA-50 > EMA-200, with EMA-20 already above
  EMA-50 ten sessions earlier. The 40-session fitted EMA-50 trend must have a
  slope of at least 0.05% per session and R² of at least 0.80.
- The pullback must remain above EMA-50 and close inside or above the EMA-20
  channel. Entry follows on a green candle above the pullback high and EMA-20
  high, no more than 5% above EMA-20 close, with RSI from 55 through 65, rising
  RSI, normalized ATR of at least 3%, and volume at or above its EMA-20.
- A second green follow-through candle must close above the first continuation
  candle, remain no more than 7% above EMA-20 close, retain RSI from 55 through
  75 with positive momentum, and keep volume at or above its EMA-20. Entry is at
  this follow-through close.
- The grammar-required exit is `pass`; Research owns outcome measurement for
  this entry-only strategy.

## Verification

Focused strategy, DSLX, historical-evaluator, and dashboard strategy API tests
passed: 75 tests in total. The API coverage requires the new file to appear in
the selectable strategy list.

A five-year Sweden Research run scanned all 753 configured tickers using the
same 15% target and 30-trading-session horizon as Issue-012. An initial broader
two-candle version produced 127 matches but only a 14.12% resolved-window hit
rate. Its observations informed stricter volatility, RSI, and trend-consistency
thresholds; a second continuation candle was then added as explicit
follow-through confirmation.

The final three-candle definition found 12 entry matches and 10 resolved visited
windows: 2 successes and 8 failures, for a 20.00% historical hit rate. No windows
were unresolved and 2 were skipped for insufficient history. Successful windows
reached the target in a median of 28.5 trading sessions. This is a very small,
in-sample historical sample and is recorded as a result, not as evidence that
the strategy is profitable.

**End of Issue-014**

# Issue-015: Diagnose and filter unsuccessful continuation entries

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Use the permissive `ha_trend_continuation2.dslx` strategy as a discovery
baseline. Determine which observable conditions distinguish unsuccessful
historical entries from successful ones, then add the smallest useful set of
causal filters to reduce failures without collapsing the opportunity set.

## Analysis approach

1. Preserve the current permissive strategy unchanged as the control.
2. Reproduce its five-year Sweden Research result using a 15% target and a
   30-trading-session horizon.
3. Separate the history chronologically into a discovery period for proposing
   filters and a later validation period that is not used to select thresholds.
4. Compare successful and unsuccessful entries across the values available at
   entry, including trend direction and consistency, EMA relationships, RSI and
   RSI slope, normalized ATR, volume relative to volume EMA, price extension,
   candle geometry, and recent price behavior.
5. Identify plausible failure modes rather than optimizing arbitrary
   combinations. Examples include entering an unestablished trend, chasing an
   overextended move, weak follow-through, insufficient participation, or
   excessive volatility.
6. Rank candidate filters by their individual contribution, then test only a
   small number of understandable combinations.
7. Create a separate tightened DSLX strategy so the permissive control remains
   available for comparison.

## Guardrails

- Every filter must use only information available at the entry candle or
  earlier; no outcome or future-candle data may enter the signal.
- Do not select a filter solely because it removes known losing rows from the
  full dataset.
- Report discovery and later validation results separately.
- Show the number of entry matches and resolved windows alongside hit rate. A
  higher hit rate from a tiny sample is not sufficient evidence of improvement.
- Prefer a small, readable rule set with a market rationale over a large fitted
  expression.
- Keep `exitstruct { pass }`; this issue evaluates entry quality through the
  Research target and horizon rather than claiming to optimize trade exits.

## Acceptance criteria

- The permissive strategy remains unchanged and serves as the documented
  baseline.
- The analysis reports the strongest observed differences between successful
  and unsuccessful entries and explains the likely failure modes they represent.
- Each proposed filter is evaluated independently before combined variants are
  considered.
- A new tightened DSLX file contains only causal, supported DSLX predicates and
  appears in the existing screening and Research strategy lists.
- The final comparison reports, for both baseline and tightened strategies,
  entry matches, resolved and unresolved windows, successes, failures, hit rate,
  success/failure quotient, and median sessions to target.
- Discovery-period improvement is not presented as successful unless the later
  validation period also improves while retaining a useful sample.
- Focused tests cover parsing, causal evaluation, strategy discovery, and the
  intended difference between permissive and tightened signals.
- Weak or inconclusive findings are reported honestly; the issue does not
  require inventing a filter when the data does not support one.

## Findings

The available resolved baseline sample runs from 9 May 2025 through 6 August
2026, so the proposed 2025 split would leave no discovery rows. The chronological
cutoff was therefore set to 1 May 2026, yielding 40 discovery and 43 later
validation windows.

Successful discovery entries had materially stronger short-term EMA-20
momentum than failures. Median normalized EMA-20 slope was 1.030% versus 0.680%
over five sessions and 0.449% versus 0.247% over ten sessions. They also showed
higher continuation-candle volume ratio, normalized ATR, RSI slope, and
follow-through gain, but those factors were less consistent in the later period.
The most plausible recurring failure mode is therefore a short three-candle
price burst occurring while the underlying short-term trend is still weak.

Four understandable filters were rerun independently with full chronological
restart behavior:

- EMA-20 ten-session slope of at least 0.30% produced a 28.57% full hit rate,
  33.33% in discovery, and 23.53% in validation.
- Continuation volume at least 1.5 times volume EMA-20 produced 21.57% overall,
  but only 13.04% in validation.
- Raising normalized ATR from 3% to 4% produced 22.92% overall and 17.39% in
  validation.
- Requiring at least 3.5% follow-through gain produced 23.08% overall and
  16.67% in validation.

Combining the EMA slope filter with the 4% ATR floor reached 32.14% overall and
25.00% in validation, but reduced validation to 12 resolved windows. That extra
restriction was rejected: its modest gain does not justify the smaller sample.

## Implementation

- Preserved `ha_trend_continuation2.dslx` unchanged as the permissive baseline.
- Added `ha_trend_continuation_tightened.dslx` with one additional causal rule on
  the final follow-through candle: `slope(ema("close", 20), 10) >= 0.30`.
- Renamed the first candle to `ema_touch` in the tightened file so its name
  reflects its actual green EMA-20 interaction rather than calling it a
  pullback.
- Kept `exitstruct { pass }` so Research remains responsible for outcome
  measurement.

## Verification

The permissive baseline produced 295 entry matches, 83 resolved windows, and 13
unresolved windows across the five-year Sweden run. Its 14 successes and 69
failures give a 16.87% hit rate, a 20.29% success/failure quotient, and a
13-session median time to target. Discovery was 9/40 (22.50%); later validation
was 5/43 (11.63%).

The tightened strategy produced 128 entry matches, 35 resolved windows, and 6
unresolved windows. Its 10 successes and 25 failures give a 28.57% hit rate, a
40.00% success/failure quotient, and an 11.5-session median time to target.
Discovery was 6/18 (33.33%, 50.00% success/failure quotient); later validation
was 4/17 (23.53%, 30.77% success/failure quotient). The later-period direction
improved, but the sample remains small and does not establish profitability.

**End of Issue-015**

# Issue-016: Discover a DSLX pattern from all independent 15/30 outcomes

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Build a pattern-discovery dataset from every permissive continuation match and
use it to derive a small, readable DSLX strategy for the fixed requirement of a
15% close-price gain within 30 trading sessions. Separate pattern discovery from
the existing non-overlapping trading traversal so valid entry sites are not
discarded before analysis.

## Outcome definition

- **Success:** A valid entry match reaches a closing price at least 15% above
  its entry close during the following 30 trading sessions.
- **Failure:** The match has 30 complete future sessions but never reaches the
  target.
- **Unresolved:** Fewer than 30 future sessions are available. Keep the count,
  but exclude these rows from success-rate calculations and model fitting.

The target and horizon remain fixed throughout discovery and validation. Do not
select a different target or horizon because it produces a more attractive
historical result.

## Dataset construction

1. Use `ha_trend_continuation2.dslx` as the permissive candidate generator.
2. Record every historical entry match independently rather than applying the
   Research success/failure restart rules.
3. Remove the unrelated requirement for a complete 250-candle generic Research
   feature vector. Require history only for the features actually selected for
   this analysis.
4. Store the ticker, entry date, outcome interval, label, and causal feature
   snapshot for every match.
5. Include trend, EMA relationships, normalized slopes, regression consistency,
   RSI state and change, normalized ATR, volume ratios, price extension, candle
   geometry, and multi-candle follow-through values when available.
6. Give overlapping matches explicit interval metadata so they can be grouped,
   purged, or weighted during validation rather than silently treated as
   independent evidence.

## Statistical discovery

- Compare successes with failures; do not search for common properties among
  successful rows alone.
- Report distributions, missingness, effect sizes, and success-rate enrichment
  for each candidate feature before testing interactions.
- Prefer robust, interpretable thresholds and a small number of economically
  understandable interactions.
- A simple regularized classifier may be used as a diagnostic or ranking tool,
  but it must be benchmarked against univariate statistics and existing DSLX
  rules. Complex models are out of scope unless the usable sample grows enough
  to support them.
- Treat repeated signals from the same ticker and overlapping 30-session outcome
  windows as correlated observations.

## Validation

1. Split observations chronologically into discovery and later validation
   periods before selecting thresholds.
2. Purge training observations whose 30-session outcome intervals overlap the
   validation boundary, and keep the final period untouched during discovery.
3. Convert only stable discovery findings into a separate candidate DSLX file.
4. Evaluate that frozen DSLX on the later independent-match validation set.
5. Run the same frozen DSLX through the normal chronological Research traversal
   to measure its behavior as an actionable strategy.

## Acceptance criteria

- The dataset accounts for every permissive match as success, failure, or
  unresolved, with counters reconciling exactly.
- The baseline reproduces the current independent-match checkpoint: 295 raw
  matches, 277 resolved outcomes, 71 successes, 206 failures, and 18 unresolved
  outcomes across the configured Sweden scope, unless underlying market data has
  changed; any change must be explained.
- Features and labels are causal, and tests demonstrate that changing future
  candles cannot change an entry feature snapshot.
- Discovery reports which characteristics distinguish successes from failures,
  including sample sizes and uncertainty, rather than only presenting selected
  winning examples.
- Overlapping labels and repeated-ticker observations cannot leak across the
  discovery/validation boundary.
- The derived DSLX remains concise, uses supported predicates, keeps
  `exitstruct { pass }`, and leaves the permissive baseline unchanged.
- Baseline and derived DSLX results are reported separately for discovery,
  validation, and normal chronological traversal, including match counts,
  resolved outcomes, successes, failures, hit rate, success/failure quotient,
  and median time to target.
- The derived DSLX is called an improvement only if it raises later-period
  performance while retaining a useful sample across multiple tickers.
- Weak or unstable evidence is reported as inconclusive; producing a supposedly
  profitable rule is not required.

## Implementation

- Added `ETF_screener.pattern_discovery` to label every DSLX entry independently,
  retain per-feature missing values, capture the complete outcome interval, and
  reconcile success, failure, and unresolved counters.
- Added `scripts/discover_continuation_patterns.py` to freeze the strategy,
  independent-match dataset, feature comparison, missingness report, and summary
  for a reproducible run.
- Added a purged chronological split at 1 January 2026. Discovery labels must
  finish before that boundary; entries starting on or after it form validation;
  crossing labels are excluded from both.
- Preserved `ha_trend_continuation2.dslx` unchanged.
- Added `ha_continuation_15_in_30.dslx`. It changes only the continuation-candle
  normalized ATR floor from 3% to the discovery-selected 5%, retains the
  three-candle structure, and keeps `exitstruct { pass }`.

## Statistical findings

The baseline checkpoint reconciled exactly: 295 matches, 277 resolved outcomes,
71 successes, 206 failures, and 18 unresolved outcomes across 160 matching
tickers. Unlike the traversal export, no match was rejected merely because a
250-candle generic feature vector was incomplete.

After purging 21 boundary-crossing labels, discovery contained 135 outcomes
across 90 tickers: 40 successes and 95 failures, for 29.63% (95% Wilson interval
22.6%-37.8%). Continuation-candle normalized ATR was the clearest complete
feature: its median was 5.64% for successes versus 3.78% for failures, with a
standardized mean difference of 0.80. EMA-20 ten-session slope, three-candle
gain, and price extension showed smaller effects; volume ratio showed little
separation.

An ATR floor of 5% was frozen before validation. In discovery it retained 45
outcomes across 28 tickers, with 25 successes and 20 failures: 55.56% (95%
Wilson interval 41.2%-69.1%). Adding EMA slope or extension barely improved that
rate while reducing the sample, so no interaction was included.

## Validation

The untouched baseline validation period contained 121 outcomes across 94
tickers: 27 successes and 94 failures, for 22.31% (95% Wilson interval
15.8%-30.5%). The frozen ATR strategy retained 62 outcomes across 46 tickers:
23 successes and 39 failures, for 37.10% (95% Wilson interval 26.2%-49.5%). Its
success/failure quotient was 58.97%, and successful outcomes reached the target
in a median of 6 sessions.

Across the complete independent dataset, the selected strategy produced 120
matches, 116 resolved outcomes, 51 successes, 65 failures, and 4 unresolved
outcomes: a 43.97% hit rate, 78.46% success/failure quotient, and 9-session median
time to target across 68 matching tickers.

The normal chronological Research traversal produced 120 entry matches, 33
resolved visited windows, 8 successes, 25 failures, and 2 unresolved windows.
Its hit rate was 24.24%, success/failure quotient 32.00%, and median time to
target 10 sessions. This improves on the permissive traversal's 16.87% hit rate,
but the traversal still excludes many short-history matches for its legacy
feature export. These historical results remain evidence for further testing,
not proof of future profitability.

**End of Issue-016**

# Issue-017: Validate the frozen 15/30 continuation strategy on Nasdaq

**State:** ✅ Structured · ✅ Signed off · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Test whether the Sweden-derived continuation pattern generalizes to a different
market by evaluating it unchanged on the repository's focused Nasdaq universe.
Treat Nasdaq as external validation, not as another opportunity to tune the
strategy.

## Frozen experiment

- Freeze `ha_trend_continuation2.dslx` as the permissive baseline.
- Freeze `ha_continuation_15_in_30.dslx` as the selected strategy, including its
  5% continuation-candle normalized ATR threshold.
- Keep the outcome fixed: a closing price at least 15% above the entry close
  within the following 30 trading sessions.
- Do not alter the DSLX rules, target, horizon, feature set, or thresholds after
  inspecting Nasdaq results.
- Use the repository's `nasdaq` scope and focused Nasdaq maintenance universe.
  Record the exact ticker list and data cutoff used so the run is reproducible.

## Analysis

1. Build independent-match outcome datasets for both frozen strategies using
   the Issue-016 labeling rules: every entry is classified as success, failure,
   or unresolved without Research traversal restarts.
2. Run both strategies through the normal chronological Research traversal as a
   separate measure of actionable behavior.
3. Report raw matches, resolved and unresolved outcomes, successes, failures,
   hit rate, success/failure quotient, median time to target, unique matching
   tickers, and 95% Wilson intervals.
4. Measure concentration by ticker and, where metadata permits, industry or
   sector so a result driven by a few technology names is visible.
5. Compare Nasdaq results with the already frozen Sweden discovery and
   validation checkpoints, while keeping the markets separate in all tables.
6. Explain differences between independent-match results and normal traversal,
   including history requirements, overlapping entries, and restart behavior.

## Interpretation rules

- Call the Nasdaq result supportive only if the selected strategy improves on
  the permissive baseline while retaining a useful sample across multiple
  tickers and its uncertainty is reported.
- Do not call the strategy validated merely because its point estimate is above
  the Sweden baseline or because a small number of Nasdaq trades succeeded.
- Report a weaker, reversed, sparse, or highly concentrated result as
  inconclusive or non-generalizing without modifying the frozen strategy.
- Treat this as a transportability check, not proof of profitability. The test
  does not include transaction costs, slippage, position overlap, or portfolio
  sizing unless those already belong to the normal traversal.
- State the survivorship limitation explicitly: the current focused Nasdaq
  universe can omit delisted or formerly liquid securities and may be selected
  using information unavailable at historical entry dates.

## Acceptance criteria

- The command and artifacts identify the frozen strategy files, exact ticker
  universe, data cutoff, target, horizon, and run timestamp.
- Success, failure, and unresolved counters reconcile exactly for each strategy.
- The two strategies use identical Nasdaq data and outcome logic.
- No Nasdaq observation influences strategy selection or threshold tuning.
- Results include independent-match and normal-traversal views, with sample
  sizes and uncertainty alongside rates.
- Ticker and available sector concentration are reported rather than hidden by
  aggregate averages.
- Sweden and Nasdaq findings are presented separately, followed by a concise
  conclusion on whether the pattern transported across markets.
- Automated tests cover scope selection, frozen parameters, counter
  reconciliation, and a guard against accidental Nasdaq-based retuning.

## Out of scope

- Training a machine-learning model on the combined Sweden and Nasdaq data.
- Changing the 5% ATR threshold or adding Nasdaq-specific DSLX conditions.
- Claiming live-trading readiness from historical target-hit rates alone.

## Implementation

- Added `scripts/validate_continuation_nasdaq.py`, a dedicated experiment with
  the Nasdaq scope, 15% target, 30-session horizon, and five-year history fixed
  as constants rather than tunable command-line arguments.
- Added SHA-256 guards for both signed-off DSLX files. The command stops if
  either strategy changes, preventing silent Nasdaq-based retuning.
- Evaluated both strategies on the same prepared frames for every member of the
  focused Nasdaq universe and exported separate independent-match, normal
  traversal, and per-ticker concentration CSVs.
- Recorded the complete resolved ticker list, focus-universe selection date,
  per-ticker market-data cutoff, strategy hashes, run timestamp, parameters,
  Sweden reference checkpoints, limitations, and statistical summaries.
- Added automated coverage for frozen parameters and hashes, mutation
  rejection, counter reconciliation, Wilson uncertainty, concentration, and
  the predeclared cross-market interpretation rule.

## Results

The run resolved all 400 members of the fixed Nasdaq Liquid 400 universe. The
focus list was selected as of 4 September 2026, and every ticker's stored data
ended on 18 September 2026.

For independent matches, the permissive strategy produced 2,020 matches: 1,991
resolved outcomes, 751 successes, 1,240 failures, and 29 unresolved outcomes.
Its hit rate was 37.72% (95% Wilson interval 35.62%-39.87%), its
success/failure quotient was 60.56%, and successful outcomes reached the target
in a median of 11 sessions across 354 matching tickers.

The frozen selected strategy produced 1,041 independent matches: 1,022 resolved
outcomes, 522 successes, 500 failures, and 19 unresolved outcomes. Its hit rate
was 51.08% (95% Wilson interval 48.01%-54.13%), its success/failure quotient was
104.40%, and successful outcomes reached the target in a median of 9 sessions
across 228 matching tickers. This is a 13.36 percentage-point improvement over
the permissive baseline.

Normal traversal showed the same direction. The permissive strategy resolved
1,361 windows with 522 successes and 839 failures, for a 38.35% hit rate (95%
Wilson interval 35.81%-40.97%). The selected strategy resolved 671 windows with
349 successes and 322 failures, for a 52.01% hit rate (95% Wilson interval
48.23%-55.77%). Its 13.66-point gain, 108.39% success/failure quotient, and
9-session median remained stronger than the permissive traversal.

The result was not dominated by one ticker: no ticker contributed more than
1.34% of selected matches or 1.92% of selected successes. Sector concentration
could not be calculated because the current Nasdaq metadata contains no sector
or industry fields.

Under the predeclared interpretation rules, this is supportive evidence that
the frozen volatility filter transports beyond Sweden. It is not proof of
profitability. The present-day liquid-400 universe has survivorship and
selection bias, independent matches can overlap, and these target-hit results
do not model transaction costs, slippage, position sizing, or constrained
portfolio capital.

**End of Issue-017**

# Issue-018: Add a two-session recent-signal continuation variant

**State:** ✅ Structured · ✅ Signed off · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Add a separate screener strategy that shows the validated
`ha_continuation_15_in_30` pattern when it completed on either the newest daily
candle or the immediately preceding daily candle. This makes a signal usable
for more than one screener session without changing the pattern that was
validated in Issues 016 and 017.

## Proposed strategy

- Create `strategies/dslx/ha_continuation_15_in_30_recent.dslx`.
- Copy `ha_continuation_15_in_30.dslx` exactly except for:
  - give the strategy a distinct `ha_continuation_15_in_30_recent` name;
  - replace `scan latest` with `scan within 2 candles`.
- Keep the original `ha_continuation_15_in_30.dslx` unchanged as the frozen
  research strategy.
- Keep the +15% target and 30-session horizon as research context only;
  `exitstruct { pass }` remains unchanged.

## Screener behavior

- A pattern ending on the latest stored candle appears as an entry signal with
  age 0.
- A pattern ending one trading session earlier appears as a recent entry with
  age 1.
- Calendar weekends and holidays do not consume the two-candle window because
  recency is measured in stored trading sessions.
- Each matching ticker may appear for both endpoints only if the complete
  three-candle pattern independently ends on both candles.

## Acceptance criteria

- The new variant is listed separately in the screener strategy selector.
- The original validated DSLX file and its frozen SHA-256 hash remain unchanged.
- Apart from strategy name and scan directive, the new file is structurally
  identical to `ha_continuation_15_in_30.dslx`.
- Tests prove that an age-0 and an age-1 match are visible, while an age-2 match
  is excluded.
- Tests prove that the displayed age and status distinguish a current entry
  from a recent entry.
- A current Nasdaq scan is reported as a point-in-time smoke test, not as a new
  backtest or an opportunity to retune the rules.

## Current checkpoint

With Nasdaq data ending 18 September 2026, the unchanged latest-only strategy
has no matches. A read-only two-session diagnostic finds four age-1 matches,
all ending 17 September 2026: AMD, ILMN, TEM, and TWST. This checkpoint may
change when market data is refreshed.

## Implementation

- Added `ha_continuation_15_in_30_recent.dslx` as a separately selectable
  strategy.
- Changed only the strategy name, its run binding, and the scan directive to
  `scan within 2 candles`; all universe, candle, entry, and exit rules remain
  identical to the frozen strategy.
- Preserved the original file unchanged at SHA-256
  `8ca01964b919b1c3b583c110c48c49d9745e24d42d8417481e6c35c2d79c564c`.
- Added tests for exact structural equivalence, catalogue discovery, age-0 and
  age-1 inclusion, age-2 exclusion, and current-versus-recent status display.

## Verification

The point-in-time smoke scan evaluated all 400 focused Nasdaq tickers using
data through 18 September 2026. It returned four age-1 recent entries—AMD,
ILMN, TEM, and TWST—all with pattern endpoints on 17 September 2026. There were
no age-0 entries. This confirms the intended screener behavior and is not a new
backtest or strategy-selection result.

**End of Issue-018**

# Issue-019: Add resistance-aware headroom to compression-breakout DSLX

**State:** ✅ Structured · ✅ Signed off · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Create an experimental compression-breakout DSLX strategy that rejects an
entry when a historically confirmed, still-active resistance zone obstructs
the path to a 13% target. Extend DSLX with explicit level and observation
syntax so the resistance calculation is causal, inspectable, and reusable
rather than hidden in strategy-specific Python code.

## Preserve the current strategy

- Keep `ha_compression_breakout.dslx` unchanged.
- Create `ha_compression_breakout_headroom.dslx` as a separate strategy.
- Copy the current compression and breakout rules exactly before adding the
  resistance definition, observations, and headroom predicate.
- Keep `exitstruct { pass }`; the 13%/30-session requirement remains a Research
  outcome, not an implied exit implementation.

## Proposed DSLX surface

Add a named level definition inside a strategy:

```dslx
level overhead_resistance {
  lookback 1260
  pivot_span 3
  min_touches 2
  min_separation 10
  zone_width_atr 0.5
  invalidate_closes 3
  invalidation_atr 0.5
}
```

Add an optional observation block to a named candle:

```dslx
observe {
  resistance_exists: overhead_resistance.exists
  resistance_lower: overhead_resistance.lower
  resistance_upper: overhead_resistance.upper
  resistance_touches: overhead_resistance.touches
  resistance_age_sessions: overhead_resistance.age_sessions
  target_blocked: overhead_resistance.blocks(close * 1.13)
  target_headroom_pct: overhead_resistance.headroom_pct(close * 1.13)
}
```

Add the experimental entry predicate:

```dslx
&& overhead_resistance.clear_to(close * 1.13, atr(14) * 0.5)
```

## Resistance semantics

1. Use only finalized candles available at the focal entry candle. Future
   candles must never change the level or any exported observation.
2. Detect confirmed swing highs and swing lows with three candles on each side.
   A pivot is usable only after its right-hand confirmation candles exist.
3. Cluster pivots into zones whose prices are within 0.5 entry-time ATR. Treat
   adjacent pivots from the same encounter as one interaction.
4. Require at least two independent interactions separated by 10 trading
   sessions. Highs and lows may confirm the same zone because support can later
   become resistance.
5. Give otherwise valid interactions equal strength throughout the 1,260-session
   lookback; do not introduce an untested age-decay function.
6. At the focal candle, consider only active zones above the entry price. The
   nearest such zone is `overhead_resistance`.
7. Invalidate a zone when three finalized closes exceed its upper edge by at
   least 0.5 ATR. An invalidated historical resistance must not remain an
   overhead barrier.
8. `blocks(target)` is true when an active zone's lower edge is at or below the
   requested target price.
9. `clear_to(target, buffer)` is true when no active zone begins at or below the
   target plus the requested buffer. No overhead resistance in the five-year
   lookback therefore passes.
10. Missing or insufficient history must be explicit in observations and must
    not silently masquerade as confirmed clear headroom.

## Research and interpretation

- Export resistance observations for every matched entry so blocked and clear
  candidates can be compared independently of the normal traversal restart
  rules.
- Evaluate the unchanged compression breakout and the headroom-filtered copy
  with the fixed 13% target and 30-session horizon.
- Report independent matches and normal traversal separately, including sample
  size, successes, failures, unresolved outcomes, hit rate, success/failure
  quotient, median target time, and 95% Wilson intervals.
- Break out outcomes by blocked, target-collision, clear, and no-resistance
  classifications before judging the hard filter.
- Treat all resistance parameters as an explicit experimental hypothesis. Do
  not tune them against Xetra after its current external-validation outcome is
  known.

## Acceptance criteria

- DSLX parses, validates, and evaluates named resistance levels and observation
  blocks with clear error messages for invalid parameters or references.
- Tests demonstrate pivot confirmation delay and prove that altering future
  candles cannot change an entry-time level or observation.
- Tests cover two independent touches, minimum separation, mixed high/low
  confirmation, zone clustering, invalidation, missing history, no-resistance,
  blocked-target, and buffered-clear cases.
- Observation fields appear in Research exports with stable, descriptive
  column names.
- The original compression-breakout file remains byte-for-byte unchanged.
- The new strategy differs from it only by its name, run binding, resistance
  definition, observation block, and headroom condition.
- A frozen comparison is reported without claiming profitability or silently
  optimizing the resistance parameters.

## Implementation

- Extended the safe DSLX parser with named `level` definitions and per-candle
  `observe` blocks. Invalid, missing, duplicate, or unsafe settings and
  references fail during parsing with specific errors.
- Added a causal `ResistanceLevel` value with `exists`, zone boundaries,
  touches, age, history coverage, `blocks`, `clear_to`, and `headroom_pct`.
- Implemented three-candle pivot confirmation, ATR-width clustering, independent
  interaction separation, mixed high/low confirmation, three-close
  invalidation, one-year minimum usable history, and a 1,260-session maximum
  lookback.
- Cached confirmed pivots once per ticker and resistance results per endpoint so
  historical evaluation remains practical.
- Added explicit observation columns to Research exports and an observation-only
  comparison path so blocked entries are measured rather than disappearing
  before analysis.
- Added `ha_compression_breakout_headroom.dslx` as a separate experimental
  strategy. The original compression breakout remains byte-for-byte unchanged
  at SHA-256
  `f94c36bdefa22fb6900ec7e020fc3dce8f264eda27534c27bd30ba6b2c006745`.
- Added `scripts/compare_compression_headroom.py` with frozen strategy hashes,
  Nasdaq scope, 13% target, 30-session horizon, and three-year history.

## Verification

The comparison evaluated all 400 focused Nasdaq tickers without changing the
signed parameters. The observation-only independent baseline reconciled to 69
matches: 66 resolved outcomes, 48 successes, 18 failures, and 3 unresolved
outcomes. Its hit rate was 72.73% (95% Wilson interval 60.96%-82.00%).

The headroom filter retained only 9 independent matches and 8 resolved
outcomes: 4 successes and 4 failures. Its 50.00% hit rate had a wide 95% Wilson
interval of 21.52%-78.48%.

Normal traversal reproduced the user's checkpoint exactly for the unchanged
baseline: 45 successes and 18 failures across 63 resolved windows, a 71.43%
hit rate (95% Wilson interval 59.30%-81.10%), 250.00% success/failure quotient,
and 8-session median time to target. The headroom traversal retained 8 resolved
windows with 4 successes and 4 failures, a 50.00% hit rate, 100.00%
success/failure quotient, and 6-session median.

The classification result contradicted the hypothesis behind the hard filter.
The supposedly blocked group contained 56 resolved outcomes with 42 successes
and 14 failures, for a 75.00% hit rate (95% Wilson interval 62.31%-84.48%). The
no-resistance group was 4/7, the buffered-clear group was 0/1, and the
target-collision group was 1/1. The latter groups are much too small for strong
conclusions.

The signed hard resistance filter is therefore **not supported** and should not
replace `ha_compression_breakout.dslx`. The result is consistent with a
compression breakout being a level-breaking event: established resistance may
describe what the setup is attempting to break rather than identify trades to
discard. The new DSLX remains available for inspection and further untouched
validation only; its parameters were not retuned after this result.

**End of Issue-019**

# Issue-020: Discover profitable EMA-20 emergence setups

**State:** ✅ Structured · ✅ Signed off · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Use `strategies/dslx/ha_compression_breakout.dslx` as the reference and explore
whether other simple EMA-20 emergence setups have better historical outcomes.
The experiment is about discovering a useful setup shape, not assuming one
specific replacement condition in advance.

## EMA emergence event

Identify upward journeys through the existing EMA-20 low/high channel:

1. The journey starts while the complete Heikin-Ashi candle is below the lower
   EMA-20 boundary, so even its upper wick does not intersect the channel:
   `high < ema("low", 20)`.
2. Subsequent finalized candles may enter and move through the channel.
3. The experiment ends at the first candle whose lower wick has left the upper
   EMA-20 boundary, meaning the entire candle is above it:
   `low > ema("high", 20)`.
4. Measure the forward outcome from that completion candle's close using the
   established fixed requirement: a 13% gain within 30 trading sessions.

If a new below-channel candle occurs before completion, restart the journey
from that latest candle. Do not use future candles when calculating either EMA
boundary or any feature at the completion point.

## Discovery method

- Use Sweden for the experiment and record the exact tickers, dates, coverage,
  and data snapshot available locally.
- Extract every completed EMA-20 emergence event before applying the other
  compression-breakout filters.
- Describe and compare simple, DSLX-expressible setup characteristics such as
  journey duration, number of green candles, upward progress in opens/closes,
  channel-contact shape, and volume behavior.
- Compare each useful subgroup with both the unfiltered emergence population
  and the current `ha_compression_breakout` results on the same Swedish data.
- Report resolved samples, successes, failures, unresolved outcomes, hit rate,
  success/failure quotient, median time to target, and 95% Wilson intervals.
- Reject tiny apparent winners and disclose all tried conditions so the result
  is not selected only because it happened to score highest.

## Strategy-file scope

- Freeze and record the current `ha_compression_breakout.dslx` hash before the
  experiment.
- Do not change RSI, RSI slope, ATR, EMA period, trend quality, volume,
  liquidity, universe, target, horizon, or exit behavior while comparing EMA
  setup shapes.
- Do not apply the earlier proposed `open < ema("low", 20)` / `high >=
  ema("low", 20)` replacement; it was an overly narrow interpretation.
- Keep the current strategy file unchanged while discovering and measuring the
  alternatives. If the evidence supports a specific DSLX setup, present its
  exact proposed diff and results for a further sign-off before replacing the
  compression condition in this file.

## Deliverables

- A reproducible Sweden-focused discovery script and machine-readable results.
- A concise report showing the full emergence population, all evaluated simple
  setup shapes, the present strategy baseline, sample sizes, and uncertainty.
- The exact DSLX expression for the strongest defensible setup, if one exists;
  otherwise an explicit finding that the search did not identify a reliable
  improvement.

## Acceptance criteria

- Tests prove the start and completion boundaries, restart behavior, causal EMA
  calculation, and 13%-within-30-session outcome calculation.
- The completion candle is always the first finalized candle satisfying
  `low > ema("high", 20)` after the below-channel start.
- Research artifacts record the source hash and enough input metadata to repeat
  the experiment.
- No production DSLX condition is changed merely because of an in-sample point
  estimate; any recommended edit is shown separately for explicit approval.

## Implementation

- Added a causal EMA-emergence extractor that uses Heikin-Ashi candles and the
  same EMA calculation as DSLX. A new candle fully below EMA-20(low) resets the
  journey, and the first later candle fully above EMA-20(high) completes it.
- Added independent +13%-within-30-session outcome labels and normal-traversal
  selection using the project's success/failure restart rules.
- Added a fixed, disclosed candidate set for journey duration, completion
  colour, green-candle share, upward-close share, and completion volume. No
  conditions were added after viewing the outcomes.
- Added `scripts/discover_ema_emergence.py`, which freezes the current strategy
  at SHA-256
  `f94c36bdefa22fb6900ec7e020fc3dce8f264eda27534c27bd30ba6b2c006745`,
  records the exact Swedish universe and data coverage, exports every candidate,
  and generates JSON and Markdown summaries.
- Kept `strategies/dslx/ha_compression_breakout.dslx` unchanged because the
  discovery did not support a replacement.

## Verification and result

The run resolved 753 Swedish tickers, all with local data. Although the runner
allowed up to five years, actual histories began between 3 May 2024 and 17
August 2026, with per-ticker cutoffs between 16 July and 18 September 2026.
The evidence is therefore materially shorter than five years for every ticker.

The full emergence population contained 1,980 independent events: 1,802
resolved outcomes, 386 successes, 1,416 failures, and 178 unresolved outcomes.
Its hit rate was 21.42% (95% Wilson interval 19.59%-23.37%). Normal traversal
was nearly identical at 21.27% across 1,791 resolved outcomes.

The strongest sample-qualified subgroup required a green completion candle and
completion volume at least EMA-20. It produced 164 successes and 500 failures
across 664 resolved independent outcomes: a 24.70% hit rate (95% Wilson interval
21.57%-28.12%). Normal traversal was 24.62% across 662 resolved outcomes. The
green requirement added almost nothing: volume alone was 24.66% across 665
resolved outcomes.

The unchanged compression-breakout baseline produced only 10 resolved
independent matches, split 5 successes and 5 failures, for 50.00% with a very
wide 23.66%-76.34% Wilson interval. Its normal traversal had 3 successes and 2
failures. The baseline sample is too small for a firm superiority claim, but no
tested emergence setup exceeded its point estimate, and the best emergence
filter improved only modestly over the unfiltered emergence population.

The conclusion is **no strategy change**. This EMA journey is common but did
not reveal a more profitable historical setup under the signed tests. The full
report and reproducible artifacts are in
`data/research/issue020_ema_emergence_v2/`.

Tests cover reset behavior, first-completion selection, causality against future
mutation, fixed-target labelling, candidate selection, and traversal. The 101
relevant DSLX, Research, discovery, and emergence tests pass. Black, Ruff,
Mypy, strategy-hash verification, and `git diff --check` also pass.

**End of Issue-020**

# Issue-021: Compare single-candle EMA-20 compression states

**State:** ✅ Structured · ✅ Signed off · ✅ Implemented · ✅ Tested · ✅ Verified

## Goal

Directly compare alternative EMA-20 positions of the single named
`compression` candle in `ha_compression_breakout.dslx`. The alternatives are
separate test cases representing progressively higher candle positions; they
are not consecutive steps in one multi-candle journey.

## Exact test cases

Keep the existing `is_green` condition and substitute exactly one of these EMA
conditions into the `compression` candle for each test:

1. **Entire candle below the lower EMA-20**

   ```dslx
   ema("low", 20).candle_under
   ```

   The candle high is below EMA-20(low), so neither body nor wick touches it.

2. **Upper wick intersects the lower EMA-20**

   ```dslx
   ema("low", 20).upper_wick_intersects
   ```

   The body remains below EMA-20(low), while the upper wick reaches it.

3. **Body intersects the lower EMA-20**

   ```dslx
   ema("low", 20).body_intersects
   ```

   The candle body reaches across EMA-20(low).

4. **Current control: body inside the EMA-20 low/high channel**

   ```dslx
   ema("low", 20, "high", 20).body_within
   ```

   The complete body is between EMA-20(low) and EMA-20(high).

These cases are evaluated independently. Do not require a ticker to progress
through one state before it can match another.

## Frozen comparison

- Use `strategies/dslx/ha_compression_breakout.dslx` as the control template and
  record its SHA-256 before testing.
- Change only the signed EMA expression in the `compression` candle. Keep the
  breakout candle, entry structure, EMA period, RSI, RSI slope, ATR, trend,
  volume, liquidity, universe, scan mode, entry price, and exit structure
  identical.
- Run all four variants against the same Swedish tickers, data snapshot, dates,
  and coverage.
- Use the fixed 13% target within 30 trading sessions.
- Report independent matches and normal traversal separately, including raw and
  resolved samples, successes, failures, unresolved outcomes, hit rate,
  success/failure quotient, median target time, matching tickers, and 95%
  Wilson intervals.
- Compare match overlap so it is clear whether one state is a subset of another
  or identifies genuinely different entries.

## Deliverables

- A reproducible four-way comparison script with frozen source hash and exact
  generated DSLX for every variant.
- Machine-readable matches, overlap counts, input coverage, and summary data.
- A concise report ranking the four conditions while keeping sample size and
  uncertainty visible.
- The exact proposed one-line DSLX change if a non-control state is sufficiently
  supported. Do not modify the production strategy until the results and diff
  receive a further explicit sign-off.

## Acceptance criteria

- Automated structural checks prove that the four generated strategies differ
  only in the named compression EMA expression and internal comparison name.
- Geometry tests distinguish fully below, upper-wick intersection, body
  intersection, and body-within-channel candles at their inclusive boundaries.
- Every variant uses identical Swedish inputs and the same causal 13%/30-session
  outcome calculation.
- The report does not call a tiny or statistically indistinguishable result a
  winner and states the shorter actual cache coverage explicitly.
- `ha_compression_breakout.dslx` remains byte-for-byte unchanged during the
  comparison.

## Implementation

- Added a fail-closed variant generator for the four signed compression states.
  It requires the frozen control expression exactly once, changes only that
  expression and the internal comparison name, and can normalize every variant
  back to the exact control source for structural verification.
- Added `scripts/compare_compression_states.py`, frozen to control SHA-256
  `f94c36bdefa22fb6900ec7e020fc3dce8f264eda27534c27bd30ba6b2c006745`.
  It evaluates every variant over the same loaded Swedish frames, exports the
  generated DSLX sources and their hashes, and reports independent matches,
  normal traversal, pairwise overlap, universe metadata, and uncertainty.
- Added geometry, boundary, source-generation, empty-result, and report-rendering
  tests. Empty candidate sets remain explicit rather than failing or being
  silently omitted.

## Verification and result

The comparison evaluated the same 753 Swedish tickers for every state with a
13% target and 30-session horizon. Local histories began between 3 May 2024 and
17 August 2026 and ended between 16 July and 18 September 2026, so the available
evidence remains substantially shorter than the requested five-year ceiling.

Independent outcomes were:

- `candle_under`: 1 resolved match, 0 successes and 1 failure (0.00%; 95%
  Wilson interval 0.00%-79.35%).
- `upper_wick_intersects`: 2 resolved matches, both successes (100.00%; 95%
  Wilson interval 34.24%-100.00%).
- `body_intersects`: 4 resolved matches, 1 success and 3 failures (25.00%; 95%
  Wilson interval 4.56%-69.94%).
- `body_within_control`: 10 resolved matches, 5 successes and 5 failures plus
  1 unresolved match (50.00%; 95% Wilson interval 23.66%-76.34%).

Normal traversal had no resolved windows for `candle_under` or
`upper_wick_intersects` because their matches lacked the required complete
Research feature history. `body_intersects` was 0/2, while the control was 3/5
for 60.00%. Every pair of states had zero shared `(ticker, entry_date)` entries,
confirming that they selected genuinely different setups in this sample.

The two upper-wick successes are interesting but far too few to establish that
the condition is better. No non-control state met the declared minimum of 30
resolved outcomes across 10 tickers, and none beat the control in both
independent and normal-traversal views. The conclusion is therefore **no change
supported**; `ha_compression_breakout.dslx` remains byte-for-byte unchanged.

The canonical report and artifacts are in
`data/research/issue021_compression_states_v2/`. All 107 relevant tests pass.
Black, Ruff, Mypy, the frozen strategy hash, structural normalization, and
`git diff --check` pass.

**End of Issue-021**

# 🟧 <span style="color:#f59e0b">Issue-022: Let DSLX own Nasdaq liquidity filtering</span>

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Problem

Selecting the Nasdaq scan scope currently applies a hard-coded application-level
vitality filter before the DSLX program runs. The gate restricts the input to
the 400 symbols in `config/nasdaq_focus.json` and also applies fixed recent
price, volume, dollar-turnover, activity, history, and freshness thresholds.

Liquidity selection is already part of the DSLX format. Active strategies can
declare their intended rules explicitly, for example:

```dslx
universe liquid_selected {
  from universe.selected
  require liquidity {
    avg_turnover(20) >= 1_000_000
    median_turnover(20) >= 500_000
    active_sessions(20) >= 20
  }
}
```

The pre-filter therefore duplicates strategy policy outside the DSLX file. It
also prevents DSLX from evaluating Nasdaq symbols excluded by the focused 400,
even when those symbols satisfy the liquidity contract written in the selected
strategy.

## Goal

Pass the complete selected Nasdaq catalogue to DSLX evaluation and make the
DSLX universe declaration the single source of truth for strategy-specific
liquidity filtering.

## Requirements

- Do not call `filter_low_vitality_nasdaq_tickers` as a precondition for a DSLX
  screen, backtest, or DSLX-gated research run.
- Resolve `universe.selected` from the complete catalogue associated with the
  selected Nasdaq scope, subject only to identity, exchange membership, valid
  local OHLC data, and an explicit user-selected ticker list.
- Apply `require liquidity` clauses exactly as declared in the loaded DSLX
  program. Do not silently add price, volume, turnover, active-session, top-N,
  or freshness thresholds that are absent from that program.
- Keep DSLX liquidity calculations currency agnostic. A numeric price or
  turnover unit is interpreted in the instrument's native quote-currency units;
  do not assume USD, convert through FX rates, or vary the DSLX calculation by
  currency. For example, `avg_turnover(20) >= 1_000_000` means one million
  quote-currency units per session whether the instrument is quoted in USD,
  EUR, SEK, or another currency.
- Use currency-neutral names such as `turnover` or `quote_turnover` in DSLX,
  results, logs, and newly touched internal interfaces. Do not describe the
  metric as `dollar volume` unless it is explicitly restricted to USD-quoted
  instruments.
- A DSLX program without a liquidity clause must receive every otherwise valid
  symbol in the selected Nasdaq scope.
- Keep data-maintenance decisions separate from strategy evaluation. A focused
  refresh list may control which symbols are proactively updated, but it must
  not masquerade as a DSLX screening rule.
- Use the official Nasdaq catalogue as the authoritative incremental-refresh
  universe. A smaller high-priority list may determine refresh order, but must
  not prevent the remaining catalogue from being refreshed.
- Reject a Nasdaq symbol before DSLX evaluation when its newest stored candle is
  older than the required Nasdaq market date. This is a data-integrity rule, not
  a strategy or liquidity rule.
- Ensure screen, backtest, and research paths use the same universe semantics.
- Report enough counts to distinguish the catalogue size, symbols with usable
  local data, symbols rejected as stale, symbols rejected by DSLX liquidity, and
  symbols evaluated by the strategy.

## Acceptance criteria

- A Nasdaq DSLX screen can evaluate a symbol outside
  `config/nasdaq_focus.json` when it has valid local data and passes the DSLX
  liquidity clause.
- Changing only the DSLX liquidity thresholds changes the qualifying universe
  without requiring a Python or configuration change.
- The same OHLCV values produce the same DSLX liquidity decision regardless of
  whether the instrument metadata labels the quote currency USD, EUR, SEK, or
  another currency; no FX lookup or conversion participates in evaluation.
- User-visible and newly touched internal output calls the native
  `price * volume` metric turnover rather than dollar volume.
- A program with no `require liquidity` clause is not reduced to the focused
  400 or by the hard-coded Nasdaq vitality constants.
- Tests cover an out-of-focus qualifying symbol, an in-focus symbol rejected by
  DSLX, a strategy with no liquidity clause, and consistent universe behavior
  across screen, backtest, and research flows.
- Existing Xetra, Sweden, and explicit custom-list scope behavior remains
  unchanged.
- A stale out-of-focus symbol cannot satisfy `scan within N candles` by counting
  backward from an obsolete final candle.
- A normal Nasdaq refresh schedules the complete official catalogue, downloads
  only each cached symbol's missing tail, and processes the former focused set
  first as an optimization.

## Implementation

- Structural DSLX screens now resolve Nasdaq identities from the complete
  `config/nasdaq.json` catalogue. The blacklist remains an explicit host-level
  data-validity exclusion, while `config/nasdaq_focus.json` and the hard-coded
  vitality query no longer restrict DSLX input.
- Saved/editor DSLX backtests and backtest matrices use all locally stored
  members of the official Nasdaq catalogue without applying the focused
  vitality gate.
- DSLX-gated sliding-window research requests the full locally stored Nasdaq
  catalogue and lets its parsed DSLX universe apply liquidity historically.
  Non-DSLX shortlist, playbook, and control-screen behavior is unchanged.
- `DSLXProgramInterpreter` records supplied, liquidity-rejected, and evaluated
  symbol counts. Structural screen responses expose the raw catalogue count,
  host-eligible count, usable-data count, DSLX-liquidity rejection count, and
  strategy-evaluated count separately.
- Turnover remains the currency-agnostic native `close * volume` calculation;
  DSLX receives no currency metadata and performs no FX lookup or conversion.
- Nasdaq maintenance now tracks the complete active `config/nasdaq.json`
  catalogue. The former focused list is retained only as a refresh-order hint;
  cached histories receive incremental missing-tail requests and focused symbols
  are queued before the rest of the catalogue.
- Structural Nasdaq DSLX screens now require every loaded frame to reach the
  current stored Nasdaq market date before evaluation. Stale frames cannot
  manufacture recent `scan within N candles` matches, and screen payloads expose
  both `stale_symbols_rejected` and `required_market_date`.
- The structural-screen cache version was advanced so results saved before the
  freshness contract cannot reintroduce stale matches.

## Verification

The relevant DSLX, dashboard API, sliding-window research, and backtest suites
pass with 168 tests passed and one skipped. Dedicated regressions prove that an
out-of-focus Nasdaq symbol reaches a DSLX screen and backtest, an in-focus
symbol can be rejected by the DSLX liquidity clause, a program without a
liquidity clause evaluates both symbols, DSLX-gated research bypasses the
focused gate, and identical OHLCV values receive the same liquidity decision
under USD and SEK metadata.

A live run of `ha_compression_breakout.dslx` against the updated Nasdaq path
resolved 5,245 raw catalogue symbols, 5,211 host-eligible symbols after the
configured blacklist, and 2,428 symbols after DSLX liquidity. It returned the
two previously hidden matches, `AEYE` and `BEG`, confirming that the focused
400 gate no longer controls DSLX results.

The extended freshness verification used a database whose required Nasdaq date
was 24 September 2026. Of 5,245 catalogue symbols, 5,211 were host-eligible,
400 had data through the required date, and 4,811 stale histories were rejected
before DSLX evaluation. `RXRX`, whose stored history ended on 22 September, no
longer appeared. The market-data and dashboard API suites pass with 95 tests,
including regressions proving that the focus list is scheduling-only and that a
stale Nasdaq frame cannot enter a structural DSLX scan.

**End of Issue-022**

# 🟦 <span style="color:#3b82f6">Issue-023: Continuous universe refresh and DSLX runner</span>

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Problem

Market refresh and DSLX screening currently depend on an interactive dashboard
action or the legacy once-per-logon PowerShell task. There is no single,
long-running entry point that refreshes every configured market universe and
then evaluates an explicitly selected set of DSLX files. As a result, data and
saved scan results can become stale when the dashboard is not open.

## Goal

Add a reliable background runner that continuously refreshes all configured
universes and runs the DSLX strategies declared in a JSON configuration file.
Keep the orchestration independent of its host so the same runner can execute in
a terminal, from Windows Task Scheduler, or through a Windows Service wrapper.

## Configuration

Add a versioned JSON configuration with these concepts:

- Whether the runner is enabled and whether it performs one cycle or runs
  continuously.
- A bounded cycle interval and retry/backoff settings; continuous mode must not
  busy-loop.
- The market universes to refresh, initially `xetra`, `nasdaq`, and `sweden`.
- Refresh controls such as worker count, staleness threshold, and whether to
  rebuild shortlist artifacts.
- An explicit ordered list of DSLX jobs. Each job names a file under
  `strategies/dslx/` and the scan scope it should use. A strategy is never run
  merely because a file happens to exist in that directory.
- Output and log locations using project-relative paths, including the canonical
  current-match CSV destination.

Unknown keys, unknown universes, duplicate jobs, path traversal, missing DSLX
files, invalid intervals, and invalid strategy syntax must fail validation with
clear diagnostics before a continuous cycle starts.

## Runner behavior

1. Acquire a single-instance lock so cycles cannot overlap with another runner
   process.
2. Refresh every configured universe using the existing incremental refresher.
   Nasdaq uses the complete official catalogue and its priority scheduling from
   Issue-022.
3. Continue to the remaining universes when one symbol fails, but record the
   failure. A universe-level failure makes the cycle degraded rather than
   silently successful.
4. After refresh completes, execute every configured DSLX job against its stated
   scope using the same structural DSLX and freshness semantics as the
   dashboard.
5. Save each job's latest result atomically, including matches, strategy hash,
   scan time, required market date, catalogue/fresh/stale/liquidity/evaluated
   counts, refresh summary, and errors. Preserve a bounded timestamped run
   history for diagnosis.
6. Build one canonical CSV snapshot from the completed cycle's configured DSLX
   jobs. Determine the newest entry date present across all matches and write
   only rows with that exact entry date. For example, as soon as at least one
   25 September entry exists, every 24 September-or-earlier row is omitted. The
   CSV is replaced atomically on every successful cycle rather than appended,
   so rows from an older date cannot linger. If there are no matches, write a
   valid header-only CSV instead of retaining obsolete rows.
7. Wait for the configured interval and repeat. Retries use bounded exponential
   backoff, and a failed cycle must not create a rapid retry loop.
8. Handle Ctrl+C, process termination, and Windows service-stop requests
   gracefully. Finish or cancel in-flight work within a bounded shutdown period,
   close database handles, and release the process lock.

## Match CSV contract

- The CSV is a current-state snapshot, not an append-only signal history.
- It combines matches from all configured DSLX jobs, while retaining columns
  that identify the strategy and scan scope responsible for each row.
- Rows are restricted to the single newest entry date found in the completed
  cycle, even when a DSLX file uses `scan within N candles` and returns older
  recent matches as well.
- The stable columns include at least entry date, ticker, strategy, scan scope,
  entry price, signal age, scan time, and required market date. Strategy-specific
  observations may be included in additional columns without changing the core
  column meanings.
- Replacement is atomic: readers see either the prior complete CSV or the new
  complete CSV, never a partially written file.
- Timestamped diagnostic result history may retain earlier cycles, but the
  canonical CSV must never retain an earlier entry date once a newer one exists.

## Command and hosting

- Add a package script entry point with `--config`, `--once`, `--continuous`,
  and `--validate-config` modes. `--once` performs exactly one complete cycle and
  returns a nonzero status for a degraded or failed cycle.
- Replace the embedded Python in the legacy PowerShell automation with a thin
  launcher for this entry point, preserving useful log output.
- Provide an idempotent Windows Task Scheduler installer as the default
  deployment because the repository already uses that mechanism and it needs no
  extra runtime dependency.
- Document how the same continuous entry point can be hosted as a true Windows
  Service. If a native service installer is included, keep its Windows-only
  dependency optional and provide install, start, stop, status, and uninstall
  commands. The core runner must not depend on Windows service APIs.

## Dashboard integration

- Add a backend API that reads the canonical match CSV and returns the same core
  match shape the dashboard already uses. The browser must not read an arbitrary
  filesystem path directly.
- Add a dashboard result source for the continuous runner's precomputed matches.
  Loading this source must not rerun market refresh or DSLX evaluation.
- Cache the parsed CSV by file modification time so repeated browser requests do
  not repeatedly parse an unchanged file. Replace the cached frame immediately
  after the runner atomically publishes a new CSV.
- Show the CSV entry date, scan completion time, required market date, strategy,
  scan scope, and stale/current status prominently. Precomputed data must never
  be presented as a just-completed live scan.
- Preserve ticker selection and chart opening for CSV-backed rows; chart history
  may still be read from the market-data database on demand.
- Allow filtering the loaded snapshot by configured strategy and scan scope
  without rerunning DSLX.
- Keep the existing live screen action available as an explicit fallback and
  diagnostic path.
- If the CSV is missing, malformed, temporarily being replaced, or uses an
  unsupported schema version, return a clear status and keep the dashboard
  usable. Do not silently launch an expensive live scan.
- The API must use the configured canonical CSV path, validate its schema and
  row types, and prevent caller-controlled path traversal.

## Safety and operational requirements

- Do not hard-code credentials, provider keys, absolute workspace paths, or a
  user account in the JSON file or service definition.
- Do not launch a second refresh or scan while the previous cycle is running.
- Use atomic result writes and retain the last valid result if a later cycle
  fails partway through. A failed or cancelled cycle must not truncate or replace
  the last successfully written canonical CSV.
- Redact provider secrets from logs and cap log/result retention.
- A partial refresh must not allow stale histories to bypass the Issue-022
  freshness gate.
- The runner must expose a machine-readable heartbeat/status document containing
  current phase, cycle start/end, next planned cycle, last successful cycle, and
  the most recent error.
- CSV-backed dashboard reads are read-only and must not trigger refreshes,
  strategy execution, or writes to the canonical result file.

## Acceptance criteria

- One command validates the JSON configuration without refreshing or screening.
- One command runs a complete refresh-and-screen cycle and exits.
- Continuous mode runs multiple non-overlapping cycles at the configured
  interval and stops cleanly.
- All three configured universes are passed to the existing incremental refresh
  service in deterministic order.
- Only DSLX files explicitly listed in JSON are evaluated, each against its
  configured scan scope.
- The canonical CSV is overwritten after each successful cycle, contains only
  the newest entry date across all configured jobs, and becomes header-only when
  the successful cycle has no matches.
- When both 24 September and 25 September matches are returned, the published
  CSV contains every 25 September match and no 24 September match.
- Saved results reconcile catalogue, fresh, stale, DSLX-liquidity-rejected, and
  evaluated counts and contain no match based on stale data.
- Per-symbol failures, universe failures, invalid DSLX, cancellation, retry
  backoff, single-instance locking, and atomic result replacement have automated
  coverage.
- The Task Scheduler installation is idempotent and starts the runner without an
  interactive terminal. Windows Service hosting is documented and, if included
  in this issue, its lifecycle commands are smoke-tested on Windows.
- The dashboard can load and filter the canonical CSV-backed snapshot without
  invoking the DSLX interpreter or market-data refresher.
- A newly published CSV becomes visible without restarting the dashboard, while
  an unchanged file is served from the modification-time cache.
- The dashboard clearly distinguishes current, stale, empty, unavailable, and
  malformed precomputed results and retains an explicit live-scan option.
- Existing dashboard-driven refresh and screen behavior remains available.

## Proposed implementation order

1. JSON schema, validation, and example configuration.
2. Reusable one-cycle orchestration and atomic result/status persistence.
3. Continuous loop, backoff, shutdown handling, and single-instance lock.
4. CLI/package entry point and tests.
5. CSV-backed dashboard API, modification-time cache, and user interface.
6. Thin PowerShell and Task Scheduler integration.
7. Optional native Windows Service adapter after the runner is stable.

## Implementation

- Added a strict, versioned JSON configuration with bounded intervals, retry
  settings, refresh controls, safe ordered DSLX jobs, project-contained output
  paths, run mode, bounded rotating logs, and fail-fast DSLX validation.
- Added a portable runner with deterministic universe refresh, per-universe
  degradation reporting, cancellation, bounded exponential retry, a
  cross-platform single-instance lock, atomic heartbeat/history/latest-result
  writes, and graceful signal handling.
- Added atomic current-match CSV publication. Successful cycles retain only the
  newest entry date across configured jobs; no-match cycles publish the stable
  header, while failed or cancelled cycles preserve the prior snapshot.
- Reused the complete catalogue, native-turnover DSLX, and market-date freshness
  semantics from Issue-022. Result metadata separates catalogue, host-eligible,
  local-data, fresh, stale, liquidity-rejected, and evaluated counts.
- Added the `stock-screener-continuous` package command with configuration-driven,
  `--once`, `--continuous`, and `--validate-config` operation.
- Replaced embedded PowerShell refresh logic with thin launchers and an
  idempotent hidden Task Scheduler installation that rejects overlapping runs.
- Added a modification-time-cached dashboard API and UI for read-only loading
  and filtering by strategy and scope. It distinguishes current, stale, empty,
  unavailable, and malformed snapshots without triggering refresh or DSLX.
- Documented Task Scheduler deployment and optional external Windows Service
  hosting without introducing a Windows-only dependency into the runner.

## Verification

The focused continuous-runner, dashboard API, PowerShell matrix, and cache-policy
gate passes 149 tests. Configuration validation succeeds through the installed
module entry point, formatting and `git diff --check` pass, and regressions cover
newest-date replacement, header-only snapshots, stale preservation, bounded
history and logging, secret redaction, lock exclusion, deterministic refresh
continuation, symbol-level degradation, retry/backoff, config-driven one-cycle
exit status, modification-time reads, filters, and malformed typed CSV rows.

**End of Issue-023**

# Issue-024: Add Pester coverage for PowerShell scripts

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ✅ Verified

## Problem

The repository contains several PowerShell launchers, maintenance commands, and
Task Scheduler helpers, but the main test workflow does not run Pester. One
Pester suite already exists at
`tests/powershell/run_all_tests.options.Tests.ps1`; it is currently isolated
from `scripts/run_all_tests.ps1`, and most script behavior has no native
PowerShell regression coverage.

## Goal

Make Pester the standard test framework for the repository's PowerShell scripts
and integrate those tests into the existing test and quality workflow.

## Requirements

- Standardize on Pester 5 and document a reproducible installation or bootstrap
  command for contributors and automation environments.
- Keep PowerShell tests under `tests/powershell/` and use the conventional
  `*.Tests.ps1` filename suffix.
- Add a `-Pester` option to `scripts/run_all_tests.ps1`; include Pester in
  `-Full`, `-All`, and `-QualityGate` runs and show it as a distinct section in
  the final summary.
- Invoke Pester through its structured result API and propagate failures through
  the repository test runner's exit code.
- Prevent recursive test execution when a Pester test exercises
  `run_all_tests.ps1` itself.
- Add focused coverage for shared script contracts, including parameter and
  argument forwarding, repository-relative path resolution, child-process exit
  code propagation, missing prerequisite diagnostics, and help behavior.
- Cover scripts with external side effects by extracting or mocking boundaries.
  Tests must not create real scheduled tasks, launch persistent background
  processes, perform network refreshes, or modify user-level configuration.
- Consolidate overlapping assertions in `tests/test_run_ps1_matrix.py` and the
  existing Pester option matrix so each behavior has one clear owning suite,
  while retaining Python coverage where it validates Python-to-PowerShell
  integration.
- Document how to run only the PowerShell suite and how it participates in the
  complete quality gate.

## Acceptance criteria

- A documented command runs every `tests/powershell/*.Tests.ps1` test with
  Pester 5 from the repository root.
- `scripts/run_all_tests.ps1 -Pester` runs the Pester suite and returns zero only
  when all Pester tests pass.
- `-Full`, `-All`, and `-QualityGate` include the Pester section without causing
  recursive invocation of the complete test runner.
- At least the root and `scripts/` test-runner launchers, workflow helpers, and
  scheduled-refresh setup paths have focused Pester coverage for their safe,
  deterministic behavior.
- Tests verify argument forwarding, working-directory independence, exit-code
  propagation, and actionable errors for unavailable dependencies.
- Scheduler, long-running, and process-launching behavior is mocked or isolated;
  running the suite leaves no scheduled tasks or background processes behind.
- A deliberately failing Pester test makes the repository test command fail and
  identifies the failed Pester test in its output or saved log.
- Existing Python tests and current PowerShell command-line behavior remain
  unchanged except for the new explicit Pester integration.

## Proposed implementation order

1. Declare and document the Pester 5 prerequisite and standalone test command.
2. Add non-recursive `-Pester` integration to the repository test runner.
3. Refactor script side-effect boundaries where required for safe mocking.
4. Expand focused Pester suites and remove genuinely duplicate matrix coverage.
5. Verify standalone, full-quality-gate, failure-propagation, and cleanup paths.

## Implementation

- Added `scripts/install-pester.ps1` to install Pester 5 or newer for the
  current user and `scripts/run_pester.ps1` as the standalone structured-result
  runner for `tests/powershell/`.
- Added `-Pester` to both test-runner entry surfaces. `-Full`, `-All`, and
  `-QualityGate` now include a distinct Pester section, and the runner selects a
  host that can load Pester 5.
- Replaced the recursive option matrix with isolated contract tests for help,
  argument forwarding, working-directory independence, and child exit codes.
- Added tests for missing paths and prerequisites, intentional failure
  propagation, workflow help paths, and the Startup installer.
- Added `-WhatIf` support to the Startup shortcut installer so its scheduled
  launch path can be verified without changing the current user's Startup
  folder.
- Documented Pester installation, standalone execution, and quality-gate
  integration in the README.

## Verification

The standalone Pester run passes 11 tests, including Windows PowerShell parsing
and the non-admin elevation guard for the scheduled-task setup script. The
focused Python launcher matrix passes 52 tests, including `-Pester` forwarding,
and every changed PowerShell file parses successfully. `git diff --check`
reports no whitespace errors.

The broader repository run collected 524 Python tests and reached two unrelated
failures in `tests/test_dslx_resistance.py`: the already modified compression
strategy files do not match that test's frozen structure and hash. Those
in-progress strategy changes were left untouched; the PowerShell-specific
verification is green.

**End of Issue-024**
