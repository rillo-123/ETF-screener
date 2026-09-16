# DSLX quality: probability of +25% within 30 trading sessions

Nasdaq US 400. Frozen prices through 2026-09-04; rules frozen on 2026-09-07.

**Metric:** among entry signals with 30 complete trading sessions of follow-up, the fraction whose price reaches a level allowing a **25% net gain** within 30 trading sessions. Entry is at the next session's actual open. Base all-in trading friction is 0.15% per side. The required raw price gain is therefore approximately 25.38%. A separate gross +25% column and closing-price check are included. These are historical hit rates, not calibrated future probabilities.

The window contains the entry session and the following 29 market sessions. A target touch uses the real daily high; the close check requires at least one daily close at or above target during the window. A daily high does not guarantee a real limit-order fill. Once a target is touched it counts even if the price later falls. The metric is not the return at the end of the window.

The main table assesses each entry signal independently, ignoring the written exit so we can measure entry opportunity. The second table respects the written exit and the one-position-per-ticker rule. Pending entry signals and entries without a complete window of price follow-up are excluded from probabilities and reported separately.

## Main ranking: later-period entries, January 2025 onward

| File | +25% net touch | Hits / complete signals | 95% block interval | Daily close +25% net | Gross +25% touch | Sample |
| --- | ---: | ---: | --- | ---: | ---: | --- |
| ha_breakout_early_days | **27.6%** | 8 / 29 | 9.7–45.9% | 27.6% | 27.6% | Limited historical sample |
| ha_breakout | **27.0%** | 374 / 1385 | 19.5–33.4% | 22.9% | 27.4% | Moderate historical sample |
| ha_breakout_liquid_filtered | **27.0%** | 374 / 1385 | 19.5–33.4% | 22.9% | 27.4% | Moderate historical sample |
| ha_breakout_liquid_filtered_struct | **27.0%** | 374 / 1385 | 19.5–33.4% | 22.9% | 27.4% | Duplicate: ha_breakout_liquid_filtered |
| ha_breakout_strict | **24.7%** | 45 / 182 | 16.8–34.1% | 20.3% | 24.7% | Moderate historical sample |
| ha_red_to_green | **23.4%** | 215 / 919 | 17.7–28.6% | 20.1% | 23.6% | Moderate historical sample |
| ha_breakout_loose | **22.7%** | 175 / 770 | 15.9–30.3% | 19.6% | 23.5% | Moderate historical sample |
| ha_dipfinder | **22.2%** | 2 / 9 | 0.0–50.0% | 11.1% | 22.2% | Limited historical sample |
| ha_three_strong_men | **21.4%** | 1132 / 5292 | 14.5–27.4% | 18.7% | 21.8% | Moderate historical sample |
| ha_breakout_average | **21.4%** | 141 / 660 | 15.4–26.9% | 18.0% | 21.7% | Moderate historical sample |
| ha_breakout_other | **21.4%** | 141 / 660 | 15.4–26.9% | 18.0% | 21.7% | Duplicate: ha_breakout_average |
| simple_green | **20.7%** | 15931 / 77028 | 16.4–25.1% | 17.7% | 21.2% | Moderate historical sample |

## Period stability and the written exits

Actual-trade rates below use only the entries that would be taken while flat and require the target to be reached before the strategy's next-open exit. On an exit day only its opening price can qualify; a later intraday rally cannot. The denominator differs from the all-signal table, so the difference is not solely the effect of exits.

| File | Full-period signal rate | Pre-2025 rate | Later rate | Later actual-trade rate before exit | Actual hits / trades | Pending signals |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ha_breakout_early_days | 18.2% | 11.8% | 27.6% | 13.8% | 4 / 29 | 1 |
| ha_breakout | 21.5% | 16.9% | 27.0% | 21.9% | 217 / 993 | 115 |
| ha_breakout_liquid_filtered | 21.5% | 16.9% | 27.0% | 21.9% | 217 / 993 | 115 |
| ha_breakout_strict | 21.2% | 19.2% | 24.7% | 21.3% | 38 / 178 | 16 |
| ha_red_to_green | 16.8% | 11.1% | 23.4% | 16.8% | 127 / 756 | 70 |
| ha_breakout_loose | 18.9% | 15.9% | 22.7% | 18.7% | 127 / 680 | 71 |
| ha_dipfinder | 20.0% | 16.7% | 22.2% | 11.1% | 1 / 9 | 1 |
| ha_three_strong_men | 15.7% | 11.5% | 21.4% | 17.9% | 314 / 1757 | 344 |
| ha_breakout_average | 17.8% | 15.2% | 21.4% | 17.5% | 106 / 607 | 63 |
| simple_green | 16.9% | 14.4% | 20.7% | 58.3% | 7 / 12 | 5982 |

## Interpretation

- The 95% intervals resample three-calendar-month blocks 2,000 times with a fixed seed. All signals in sampled months stay together. Intervals are descriptive, not corrected for comparing many strategies; persistent ticker/sector dependence remains.
- A moderate historical sample requires at least 100 later complete observations, 30 tickers, 12 active months and 20 successes. This is a reporting convention, not validation. A large rate from a small number of signals is not a reliable winner.
- Current-universe selection/survivorship bias is substantial: these are today's liquid 400, not all stocks that could have been traded historically. The later period is a historical check, not genuinely unseen testing. Cash dividends are excluded.
- The target metric was chosen by the user while the initial broader review was running, before this target analysis. It replaces the 20-session mean-return ranking as the user's primary objective; it was not selected by searching outcome horizons for the best score.
- Overlapping signals are counted separately. A higher target hit rate need not imply positive expectancy: loss sizes, stops, holding time and exits still matter. See the separate broad quality report for full-position returns, drawdown and capital use.
- `simple_green` is an entry-only baseline with no exit rule; its actual-trade count is small after the initial purchases because it then keeps holding. Duplicated files add no evidence.

## Artifacts

- [All probability metrics, period splits, yearly results and source hashes](F:/ETF-screener-data/research/dslx-quality-20260907/target25-summary.json)
- [Individual signal target outcomes](F:/ETF-screener-data/research/dslx-quality-20260907/target25-observations.json.gz)
- [Actual-trade target outcomes](F:/ETF-screener-data/research/dslx-quality-20260907/target25-actual-trades.json.gz)
- [Frozen inputs and audit manifest](F:/ETF-screener-data/research/dslx-quality-20260907/manifest.json)
- Reproduce: `.venv/Scripts/python.exe scripts/rate_dslx_target.py RUN_DIRECTORY --report reference/dslx-target25-review.md`.
