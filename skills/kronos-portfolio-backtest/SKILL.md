---
name: kronos-portfolio-backtest
description: Reconstruct and run a dated Kronos raw_score portfolio backtest in the ETF-screener repository, including position replacement and an auditable trade ledger. Use for portfolio performance questions based on historical Kronos rankings, not for a single ticker forecast.
---

# Kronos portfolio backtest

Run the requested portfolio strategy against dated data and report its value, return, trades, and open positions. Never substitute saved scores from later dates for a missing historical decision date.

## Repository context

- Read the current `config/kronos-scan.json` and relevant code before running. The scan filters, model paths, target, friction, and data paths may change.
- The canonical price store is configured by `config/paths.local.json` through `ETF_screener.config_loader.get_paths()`. The default path in `config/paths.json` may not be the active store.
- `scripts/kronos_target_research.py` supplies dated candidate selection, model forecasting, and score calculation. `src/ETF_screener/kronos_candidates.py` defines candidate rules. `src/ETF_screener/kronos_outcomes.py` defines transaction friction and the net target price. Reuse these instead of inventing a second scoring or cost formula.
- Saved `data/kronos` runs may be sparse, use different parameters, or postdate the trading decision. Inspect settings and dates before reusing them. A raw score is a fraction of model paths, not a calibrated probability.

## Portfolio rules agreed in December 2026

Use these defaults for the four-position 2026 study unless the user changes them:

1. Begin with four equal cash allocations and four distinct Nasdaq tickers. Rank from the latest completed trading session before the first entry; buy at the first 2026 trading session's open. Starting capital can be normalized to 100 and scaled to any amount.
2. Keep each position until its price reaches a **net 15% return** after the project's friction on both sides. No automatic 30-session sale, stop loss, or routine rebalance is part of this portfolio rule.
3. Check each held ticker's daily open and high against its target. If several qualify on one day, sell **only one**: the qualifying ticker with the highest `raw_score` known before that day's trading. Use a deterministic ticker tie break. The others remain held and must qualify again on a later day; a target touch does not create a pending sale.
4. Score the eligible universe using data through the sale day's close, then buy the highest ranked ticker not already held at the next trading open with that sale's proceeds. Keep the other positions and their original cost bases. Never use a closing score to select a same-day intraday sale.
5. If the market opens above a position's target, model the sale at the actual open. Otherwise, when the high reaches the target, model a fill at the target. State that daily OHLC cannot prove an intraday fill. If no eligible distinct replacement exists, retain cash until a later eligible entry under a documented rule.
6. On the final available trading date, value open positions at that day's close and include uninvested cash. Do not book unrealized positions as 15% wins.

## Execution and checks

- First verify the active Python environment, GPU/model availability, price date coverage, and candidate count. The repo `.venv` may require approved access even when its executable exists; test it before declaring it broken.
- Generate historical scores only from information available at each decision date. Use the same candidate filters, path count, model, and deterministic seed policy throughout; cache dated forecasts so retries resume without changing results. The historical Nasdaq catalogue reflects current membership, so disclose survivorship bias.
- Save a reproducible manifest of settings and data cutoff, dated rankings used for every decision, a one-row-per-trade ledger, daily portfolio equity, and a summary. Include entry and exit dates/prices, score used, costs, proceeds, realized return, open position value, and idle cash.
- Check that there are four or fewer distinct holdings, at most one sale per trading day, no purchase before its score date, no use of post-cutoff prices, and portfolio cash plus holdings reconciles after every trade. Compare any reused score to its original run's settings.
- Report the final value for a normalized starting capital and an optional user-specified amount, total return, number of completed sales, and remaining holdings. Distinguish an exact run from an incomplete or sampled study. If the full run cannot finish, give concrete progress and the blocking cause without inventing a return.
