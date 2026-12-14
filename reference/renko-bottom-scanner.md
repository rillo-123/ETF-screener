# Renko bottom scanner

Run the standalone scanner from the repository root:

```powershell
.\run-renko-bottoms.ps1
```

It reads the configured local Parquet history and scans only active symbols in `config/nasdaq.json`. Progress appears every 250 symbols. The PowerShell script saves `data/renko-bottoms.csv`; use `-Tickers AAPL,MSFT` for a small trial, `-BrickPct 1.5` for smaller bricks, `-MaxBottomAgeDays 7` for a stricter age limit, or `-Breakout` for breakout matches only. Supplied symbols must be in the Nasdaq catalog. The command only reads price history.

The underlying Python script also accepts `--source sqlite` for the local ETF database, `--path` for a different Parquet directory or SQLite file, and `--output` for an optional CSV path. Run `python scripts/scan-renko-bottoms.py --help` for all controls.

The default brick size is 2% (`--brick-pct 2`). The brick size is fixed per symbol in log price space, anchored at the first close in the selected lookback. Bricks use daily closes and a two brick reversal threshold. Daily highs and lows are ignored because their intraday order is unknown. A large daily move can create several bricks with the same date.

A match needs two or three consecutive Renko pivot lows within one brick (`--tolerance 1`), a bounce of at least two bricks between each pair (`--min-bounce 2`), and at least three consecutive upward bricks after the latest low (`-MinUpBricks 3`). Any later downward brick disqualifies that setup. The latest low must be no more than ten calendar days old relative to the symbol's latest stored price (`-MaxBottomAgeDays 10`), and within five daily bars (`-RecentBars 5`). Price must be within four bricks of the low (`--max-bricks-since-bottom 4`). The first and last lows must be within 60 daily bars (`--max-pattern-bars 60`). A triple is preferred when both patterns qualify. `-Breakout` requires the last brick to finish above the highest intervening peak. The output shows the bottom age, upward brick count, bottom and neckline levels, and whether the current stage is a rebound or breakout.

Other useful controls are `--max-pattern-bricks 40`, `--lookback 500`, and `--max-data-age-days 14`. These are pattern discovery rules, not a validated trading signal. Split errors or stale local prices can produce misleading bricks; inspect the price chart before acting on a match.
