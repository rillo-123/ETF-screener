<!-- Issue states: ✅ complete; ⬜ pending. Structured = requirements written;
Implemented = change exists; Tested = relevant automated tests pass;
Verified = acceptance criteria reviewed against the finished behavior. -->

# Issue-001: Refine the sliding-window parameter search

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ⬜ Verified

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


# Issue-002: Live research counters and reusable calculation cache

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ⬜ Verified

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


# Issue-003: Success-to-failure quotient

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ⬜ Verified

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


# Issue-004: Export labeled successes and failures for pattern discovery

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ⬜ Verified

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

# Issue-005: Causal and scale-independent trend measurements

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ⬜ Verified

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


# Issue-006: Visual pattern explorer for research results

**State:** ✅ Structured · ✅ Implemented · ✅ Tested · ⬜ Verified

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

# Issue-012: Tighten the compression breakout for Sweden

**State:** ✅ Implemented · ✅ Tested · ✅ Verified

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
