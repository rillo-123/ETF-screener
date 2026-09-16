# Next steps

- Resume by diagnosing the zero-hit live compression screen. Compare the
  current `volume >= volume_ema(20)` floor with a predeclared softer floor such
  as `0.75 * volume_ema(20)`, inspect the resulting charts, and do not change
  further conditions at the same time. The interrupted diagnostic process was
  stopped cleanly at the user's request.
- Freeze a genuinely unseen chronological holdout before further tuning the 4
  active DSLX entry rules. Keep `simple_green` as a broad baseline, and add a
  date/universe/liquidity-matched baseline so each strategy reports lift on the
  same opportunities rather than comparing unmatched signal populations.
- Reconcile the dashboard's lightweight Wilson interval with the research
  evaluator's dependence-aware three-month block interval, and label historical
  hit rates clearly rather than calling them calibrated future probabilities.

- Use `./run.ps1 -Tests -Optimization` during the next optimization iteration;
  reserve `-Full` for milestone validation now that it no longer repeats the
  complete unit suite for coverage.

- Before trusting DSLX performance rankings, honor actual execution timing/prices
  and point-in-time liquidity in historical evaluation. Five-year Nasdaq data
  is now available; assess frozen rules on separate chronological periods.

- Measure the next Nasdaq daily top-up with adaptive missing-tail fetching and
  compare refresh duration and transferred rows with the previous fixed-overlap
  run.
- After the scheduled startup refresh is idle, record a stable warm-cache live
  timing for an identical focused Nasdaq DSLX request. The deterministic cache
  regression already proves that evaluation is skipped when DB state is stable.
- Route structural DSLX chart enrichment through the native DSLX path so chart
  requests no longer emit errors from the legacy expression parser.
- Consider adding editor syntax highlighting and richer MatchList rendering for
  each named candle in a matched structure.
- Live-test the new Nasdaq source in the dashboard and decide whether the current common-stock filters and vitality thresholds should stay as-is or be tightened further around ADRs, operating companies, and liquidity.
- Decide whether Nasdaq refresh should keep using on-demand top-ups only or whether we want an explicit larger-universe maintenance command outside the GUI.

- Live-test the global, historically available screening model: agents may inspect current or past indicator state for all real tickers at the current timeline step, but must not see future returns.
- Check that winner DNA explains when to hold, when to jump while ahead, and what kind of ticker setup to jump toward.
- Live-test and tune the charged-sphere prototype: charge caps, velocity damping, zoom range, activity-centering, ticker ball sizes, and virus-agent visibility.
- Watch whether the new anchored camera still shows enough ticker density during active runs; if it remains sparse, add a density-aware viewport target instead of pure activity centering.
- Improve sphere projection polish: add drag or pan later if auto-centering feels too jumpy, and add a clearer legend for full-globe versus projected-map modes.
- Dashboard JavaScript feature split is complete. Future maintenance work can
  isolate feature state and explicit public interfaces incrementally, and split
  `app_fast.py` routers/services by feature in a separate change.
- Tune large-population grid performance before raising default density again; the current browser-safe path caps default agents dynamically, trims trails, limits drawn agents, and limits loaded history records.
- Add a compact Swarm legend for ticker colors, virus-like agents, energy bars, sense radius, and selected-agent highlighting.
- Add fuller browser-level verification for Swarm canvas interaction if Playwright becomes part of the dashboard test flow; the current Node smoke test covers basic tab switching without a real browser.
- Consider moving the Swarm simulation to a Web Worker before adding many more agents, trails, pheromone fields, or heavier visuals.
- Add import and replay from `config/swarm_agent_dna.json` after the autosaved DNA workflow proves useful.
- Add richer behavior modules next, such as low-RSI entry, EMA cross entry, dividend preference, RSI crossing its own signal line, drawdown avoidance, profit-protection jumps, and global exploration preferences.
- Decide whether market refresh should stay manual-only or whether we should offer an opt-in auto-refresh prompt when active-universe data is not at the latest available date.
- Decide whether the strict local-date freshness threshold should later become exchange-calendar aware, especially around weekends and exchange holidays.
- Add the next shortlist filters and sort controls in the UI: region, asset class, issuer, and freshness are the best follow-ups now that `Buy / Watch / Skip` is in place.
- Keep the Swedish source files in sync if the underlying Nasdaq Nordic Stockholm feed changes, and decide later whether to widen or curate the current 406-name stock list.
- Keep the Nasdaq source file in sync with the underlying Nasdaq Trader feed, and prefer regenerating `config/nasdaq.json` from the helper script instead of hand-editing the universe.
- Keep market status and refresh source-aware so the active source file drives the ticker count, refresh progress, and shortlist top-up messages.
- Keep the Sweden refresh path gentle on Yahoo by using sequential refresh plus retry and backoff, since a full 406-name burst can trigger load failures.
- Keep inspecting the newest refresh logs for any primary-universe tickers Yahoo still will not serve, and blacklist or remap only the confirmed offenders so they stop reappearing in screen and backtest runs.
- Make the visible strategy and saved-list selectors copyable with a one-click clipboard action so the current selection is easier to share.
- Consider adding saved named lists later if a single custom ticker set is not enough for the workflow.
- Add the next Swarm layer: explicit pheromone fields, richer hover overlays, and controls for seeding a run from exported top-agent DNA.
- Improve metadata quality beyond `config/etfs.json` heuristics so product scoring can include TER, fund size, domicile, and distribution policy later.
- Decide whether the shortlist tab should open charts in-place later or keep using the current screener chart surface as the single drill-down.
- Extend the same latest-market-date cache pattern to any remaining strategy-browser paths if they still repeat expensive universe scans.
- Consider whether market refresh should stop hiding the progress area when it is nested under Screen or Backtest, or whether we want a separate nested-progress model.
- Evaluate GPU acceleration only where it naturally fits: browser rendering, WebGL or WebGPU visualization, or very data-parallel simulation steps.
- Benchmark whether the process-worker backtest path is fast enough; if not, the next step is a more aggressive indicator or trade-state vectorization pass.
- Benchmark whether the scripted result cache removes enough repeat latency on the dashboard path, and only then consider deeper vectorization.
- Exercise `workflow_milestone.ps1` against a real branch state, then decide whether it should grow a dry-run mode or extra commit filters for generated artifacts.
- Keep the progress UI lightweight and expressive rather than introducing a heavier notification system.
- Let the global progress bar represent any long-running dashboard operation, not just screener or backtester work.
- Keep updating the plan docs and `progress.md` on every future implementation turn when state changes meaningfully.
