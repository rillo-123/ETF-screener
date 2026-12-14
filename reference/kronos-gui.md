# Kronos Research GUI guide

This guide covers every control and result on the **Kronos Research** tab. Start the backend with `.\run.ps1`, open `http://127.0.0.1:5000`, and choose **Kronos Research** in the tab bar. Kronos uses locally stored daily price history. You do not enter stock symbols.

## What a run does

1. The app checks the available local histories in the selected market against the activity, price, trend, risk, and data-quality rules.
2. It orders the eligible stocks by recent volume relative to normal volume, then by daily turnover. **Stocks to scan** caps how many of those candidates receive Kronos forecasts. Thus the whole local universe is *screened*, while only the selected candidates are *forecast*.
3. Kronos generates the chosen number of future price paths for each selected stock. It treats the next session's open as the entry and the close of session `n` as the deadline.
4. The result table ranks the forecast candidates. A historical validation is required before path scores are shown as estimated probabilities.

The signal date is the date of the last candle used for a row. Check it before treating a result as current. Refresh market data separately before a new run when the local candles are old; loading a saved run does not refresh or rescore it.

## Scan controls

| Control | Default | What it does |
| --- | ---: | --- |
| **Market** | Nasdaq stocks | Chooses the local Nasdaq stock, Sweden stock, or Xetra ETF universe. |
| **Stocks to scan** | 10 | Maximum eligible stocks sent to Kronos for forecasting, from 1 to 500. It does not limit the initial universe check and does not mean “return the best 10 forecasts from the whole market.” Increasing it costs more model time. |
| **Min daily turnover (market currency)** | `1M` | Requires at least this median daily traded value over the latest 20 sessions, calculated as closing price × shares traded. `k` means thousand and `M` means million: `750k`, `1.5M`, `1,5M`, and `1000000` are accepted. The currency follows the market's price data. |
| **Min price** | 5 | Excludes stocks whose latest close is below this price in the market currency. |
| **Min volume vs normal** | 1 | Requires median volume over the latest five sessions divided by median volume over the preceding 55 sessions to meet this ratio. `1` means recent volume is at least normal; `1.5` means at least 50% above normal. |
| **Max 20-day drawdown (%)** | 25 | Rejects histories whose largest close-to-close fall from a preceding peak in the last 20 sessions exceeds this percentage. |
| **Min 20-day return (%)** | 0 | Requires the latest close to beat the close 20 sessions earlier by more than this percentage. Other trend checks also apply: positive 50-session return, latest close above the 20-session average, and a 20-session average above a rising 50-session average. |
| **Min daily range (%)** | 2 | Requires the median true range over the latest 20 sessions, relative to price, to meet this percentage. It selects stocks that move enough for the setup; it does not predict the direction. |
| **Profit target (%)** | 25 | The net gain `p` to check for a target touch at any point through the deadline. It does **not** change the meaning of “profit at deadline,” which is any positive net return. |
| **Trading sessions** | 30 | Forecast horizon `n`, from 1 to 60 trading sessions. It counts sessions rather than calendar days. |
| **Model paths** | 8 | Number of separately generated future price sequences per stock, from 1 to 32. More paths make a raw fraction less coarse but increase run time; they do not automatically make it a validated probability. |
| **Min probability of profit (%)** | 50 | Display filter for **validated** deadline-profit estimates. It does not affect candidate selection, model scoring, or validation. If no deadline-profit estimate is validated, this filter does not hide the raw-score rows. |
| **DSLX comparison** | None | Adds a **DSLX match** result for an existing DSLX file. It is a comparison flag; it does not make DSLX choose the forecast candidates. |

The app also requires sufficient, recent, continuous price history. A stock that fails a filter can still rise later; these controls define the trading setup, not known winners and losers.

## Unattended scan parameters

The scheduled Nasdaq scan uses the same candidate and model rules, with settings in `config/kronos-scan.json`. It runs after a completed Nasdaq database refresh and saves CSVs under `data/kronos/automated-runs/`. Its `latest.csv` contains every scored stock; `latest-qualified.csv` applies the minimum validated profit probability when one is available.

The unattended scan has these additional candidate rules:

| Parameter | Current setting | What it does |
| --- | ---: | --- |
| `max_20d_return_pct` (`--max-20d-return-pct`) | 25 | Excludes a stock when its latest close is more than 25% above its close 20 trading sessions earlier. This runs before Kronos scoring, so other eligible stocks can take its place within `max_stocks`. The Kronos Research tab does not currently expose this maximum; its GUI scans have no upper 20-day return limit. |
| `max_price` (`--max-price`) | 50 | Excludes a stock whose latest close is above 50 in the selected market's quote currency. This limits price per share, not the number of stocks scored. |

Edit that JSON value to change future unattended scans, or override it for one run:

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
.\.venv\Scripts\python.exe scripts\run-kronos-scan.py --max-20d-return-pct 15
```

The script also accepts command-line versions of the market, `max_stocks`, turnover, price, volume ratio, drawdown, minimum 20-day return, daily range, profit target, horizon, and path count shown above. `--help` lists their exact flag names. The minimum validated profit probability only filters `qualified.csv`; it does not select or score candidates.

## Kronos Follow-Through

`run-kronos-follow-through.ps1` scans recent gainers using the same local Nasdaq histories and Kronos model. Its settings are in `config/kronos-follow-through.json`, separate from the regular unattended scan. The default setup requires a **10% close-to-close gain over the past 20 trading sessions** and scores whether a further **5% net target is touched within the next 10 sessions**. The target uses the existing 0.15% friction on each side. Other liquidity, trend, drawdown, and price filters still apply; up to 100 eligible stocks are forecast using 64 paths each.

Run the defaults from the repository root:

```powershell
.\run-kronos-follow-through.ps1
```

Override any of the four core values for one run:

```powershell
.\run-kronos-follow-through.ps1 -PastGainPct 10 -PastDays 20 -NextGainPct 5 -NextDays 10
```

The dated `observations.csv` and the published `latest.csv` are under `data/kronos/follow-through-runs/`. `candidate_recent_gain_pct` records the observed past-window gain. For this scan, `rank` orders the `raw_score` target-touch path fraction, with `raw_profit_score` as the tie-breaker. These raw fractions are model scores, **not calibrated probabilities**. A historical validation study with these exact candidate rules and target would be needed before reporting an empirical probability. The scan does not refresh price histories; run it after the Nasdaq refresh.

## Job buttons and status

| Element | Action |
| --- | --- |
| **Find next-open candidates** | Screens the local market, forecasts the selected candidates, and saves a ranked run. Use this again after refreshing data or after a successful validation if you want estimates attached to the new run. |
| **Validate probabilities for these settings** | Runs a dated historical study using the current market, candidate rules, target, horizon, and path count. It tests deadline profit and target touch separately. It can take many minutes. Changing these settings can require a new validation. |
| **Stop run** | Appears while a scan or validation job is active and requests cancellation. |
| **Status text** | Shows readiness, job progress, completion or errors, and whether historical validation is available for the current settings. A completed validation may report a historical *group* profit frequency; that is not a forecast for one stock. |

Only one Kronos job runs at a time. While it is active, the Find and Validate buttons are disabled.

### What “validated” means here

The historical study scores candidates at past dates, compares the predicted paths with later observed prices, and learns a mapping from raw path scores to observed outcome frequencies. It tests that mapping on later dates. An estimate appears only when there are enough completed examples and its Brier score improves on a constant-rate benchmark by at least 5% on the later-date test set. Deadline profit and target touch pass or fail independently.

**Profit at deadline** means buying at the next open and selling at the close of session `n` for a positive net return. **Target touch** means the daily high reaches the sale price needed for `p`% net profit at least once by then. Both calculations assume 0.15% trading friction on each side. A historical high touching a target does not establish that an order would have filled.

Validation is a check against past outcomes, not a guarantee that the next trade will work. The historical study uses the current ticker catalogue, which can omit delisted stocks.

## Saved results

**Saved results** keeps completed runs available after a page reload. The drop-down shows when a run was created, its market, how many stocks were scored, and its target and horizon. Choosing a run loads its existing table. **Download CSV** exports all saved observations for that run; the on-screen minimum probability filter does not change the saved CSV.

Completed score observations from this tab, the unattended scan, and Kronos Follow-Through accumulate in `data/kronos/history.parquet`. It preserves each run separately with its settings and signal date, so repeated forecasts for the same ticker remain distinguishable. The Parquet file records predictions; it does not automatically add the later realized trading outcome.

The line above the table reports the number scored, eligible histories, latest market date, target and horizon, path count, validation status, and any stale-data or data-quality notes. If no validated deadline-profit probability is available, it may show the later-date cohort's observed profit rate as a group benchmark.

Click any column heading to sort the displayed rows; click it again to reverse the order. Numbers sort numerically, and missing values go last. Sorting does not change the saved research rank. Click a **Symbol** to switch to the Screener tab and open that ticker in the existing interactive chart workspace.

## Result columns

| Column | Meaning |
| --- | --- |
| **Research rank** | Rank saved by the run. A validated deadline-profit estimate is used when available; otherwise the validated target-touch estimate or raw scores determine the ranking. Sorting the table does not renumber it. |
| **Symbol** | Stock or ETF ticker; click to open its chart. |
| **Signal date** | Date of the last observed candle used to generate this row. |
| **Valuation** | A current Yahoo fundamentals screen for the ten highest raw target-path scores. It uses cash flow, debt, and earnings multiples. “Uncertain” means the figures do not support a simple conclusion; “Unavailable” means the provider lookup failed. Other rows are blank. This is a screening label, not an intrinsic-value estimate or a historical signal-date valuation. The dated run saves the source metrics in `valuation-snapshot.json`. |
| **Profit at deadline (95% range)** | Validated estimate of finishing with any net gain at the deadline, with a range based on resampling historical signal dates. A dash means this estimate was not validated. |
| **Touch p% by deadline (95% range)** | Separate validated estimate that price touches the chosen net profit target by the deadline, with its historical range. A dash means this estimate was not validated. |
| **Raw profit paths** | Fraction of generated paths with a positive net return at the deadline. For example, 3 of 8 paths displays as 37.5%. This fraction is a model score, not automatically a 37.5% probability. |
| **Raw target paths** | Fraction of paths whose predicted high touches the net `p`% target by the deadline. Also a raw model score. |
| **Trend · 20-day return** | Actual change from the close 20 sessions ago to the latest close, shown as a gauge. The bar uses a fixed −50% to +50% scale. |
| **50-day return** | Actual price return over the latest 50 sessions. |
| **Volume vs normal** | Recent five-session median volume divided by the preceding 55-session median. `1.20×` means 20% above that baseline. |
| **20-day drawdown** | Largest close-to-close decline from a preceding peak during the latest 20 sessions. |
| **Median turnover** | Median closing price × daily volume over the latest 20 sessions, in the market currency. |
| **Recent range** | Median true range as a percentage of close over the latest 20 sessions. |
| **DSLX match** | Whether the chosen DSLX comparison matched this stock at the signal date; a dash means no comparison result. |

## A typical session

1. Refresh the selected market's local price data after its trading session has finished, then check the latest data date.
2. Choose the market, liquidity and trend limits, profit target, horizon, and path count.
3. Select **Validate probabilities for these settings** if you want to know whether the two probability estimates pass the historical test.
4. Select **Find next-open candidates** and wait for the saved results to load.
5. Check the signal date and validation status. Sort the columns, open interesting symbols in the chart, and use **Download CSV** if you want the full saved output.
