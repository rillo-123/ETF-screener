# 2025 Nasdaq rotation comparison

These presets define the comparison before any 2025 strategy results are
reviewed. Keep the files fixed during the study.

| Area | Rule shared by all three runs |
| --- | --- |
| Period | January 1 through December 31, 2025 |
| Universe | Nasdaq equities from the frozen input catalogue |
| Opening allocation | $100,000 split equally among up to ten available candidates with positive `raw_profit_score`, in saved ranking order. Wait if none qualify. |
| Refills | Later vacancies can be filled in ranking order with positive `raw_profit_score`. Each buy requires a full $10,000 cash ticket, including entry friction. No duplicate holdings. |
| Schedule | Trade on Mondays when the market is open. Use the previous session's close for signals and each session close for equity. The last open Monday is reserved for liquidation. |
| Exits | Initial net stop of 5%. After a profitable close, trail the highest profitable close at a distance of 10%, with the initial stop as a floor. A new peak can first affect a later session's stop. No fixed profit exit or holding deadline. |
| Friction | 15 basis points per side. Monday gaps through stops fill at the open. |
| Forecast | Kronos-small, 64 paths, 256-session lookback, 30-session horizon, 15% forecast target, seed 20261120. `ranking.json` freezes the screener filters. |

Compare the following three variants.

- **No rotation** uses only the common entry, refill and exit rules.
- **Weekly rotation** compares the weakest position by net return since entry
  with the highest-ranked eligible outside candidate. Rotate at the Monday
  open only if both have scores for the same signal session and the outside
  candidate has a higher `raw_score` and positive `raw_profit_score`.
  Reinvest the outgoing position's proceeds in its replacement.
- **Four-hit rotation** uses the same swap rule and also requires a raw-score
  advantage of at least 6.25 percentage points, equal to four hits out of 64.

Report net return, maximum drawdown, average cash, total sales and the audit
trail for each rotation. Compare with QQQ over the same period and with the
same entry cost once the earlier 2025 benchmark data is available. The frozen
catalogue reflects today's membership and may miss stocks that traded in 2025.

From the project directory, select one of the JSON presets with
`scripts/kronos_reinvest_backtest.py --settings config/backtests/2025-rotation/no-rotation.json`.
Each preset has its own output folder. The 2025 comparison has not started.
