# DSLX sketchpad: candle matching

## The central model

DSLX is not primarily a general-purpose query language. It is a **candle match
language**.

The runtime visits each eligible, finalized candle for every ticker in the
selected universe. It evaluates one complete predicate against that candle. If
the predicate is true, it emits a `Match` containing both the ticker and the
candle that was visible when the signal occurred.

```text
for each ticker in universe
  for each eligible finalized candle in ticker
    if every condition matches that candle
      emit Match(ticker, candle)
```

This makes the candle—not a list or a dataframe—the unit of evaluation. A
ticker can have more than one match, which is why the internal result is a
`MatchList`, rather than a `List<Ticker>`.

A candle is an atomic market observation at the selected timeframe: for a
daily scan it represents one trading day; for an hourly scan it represents one
hour. It occupies an interval in real time, but DSLX treats it as the single
focal event at which a decision is made. `open`, `high`, `low`, `close`,
volume, colour, body, and wicks describe what is directly visible at that
event.

Technical-analysis values have no independent identity in DSLX. An EMA, RSI,
ATR, or slope is meaningful only **at a particular focal candle** and is
computed from information available at or before that candle. In other words,
`candle.rsi(14)` means “the 14-period RSI known when this candle closed,” not
“an RSI series floating separately from candles.” This keeps every comparison
anchored to one observable market event and prevents future data from leaking
into a historical match.

For a normal screener, the eligible set is usually only the latest finalized
candle. A historical scan or backtest can select many endpoint candles. The
rule itself remains exactly the same in either case.

## Declarative shape

The language should say what candle series to inspect and what a matching
candle looks like. It should not require users to allocate objects, create a
list, or write nested loops.

```dsl
strategy ha_breakout {
  source universe.etfs
  candles timeframe "1d" as heikin_ashi
  scan latest                         // use `within 30 candles` for history

  candle breakout {
    when =>
      open > ema("low", 20)
      && open < ema("high", 20)
      && close > ema("high", 20)
      && is_green
      && rsi(14) > 50
      && ema("close", 200).slope > 0
      && rsi(14).slope > 0
      && atr(14) / close >= 0.01       // 14-day ATR is at least 1% of price
      && volume > volume_ema(20) * 1.5
      && ema("close", 20) >= 10
  }

  candle breakdown { when => close < ema("low", 20) }

  entrystruct { breakout at breakout.close }
  exitstruct { breakdown }
}
```

### Universe sources and GUI selection

`source` defines the universe for that strategy. `universe.selected` is the
explicit bridge to the GUI: it uses whichever universe the user has selected
when the strategy is run (for example Xetra, Nasdaq, Sweden, or a saved ticker
list).

```dsl
source universe.selected       // honour the user's current GUI selection
```

A concrete source is self-contained and overrides the GUI selection. It is
therefore reproducible when the same strategy is run from another screen,
scheduled job, or backtest.

```dsl
source universe.nasdaq         // always scan the Nasdaq universe
source universe.xetra          // always scan the Xetra universe
source universe.sweden         // always scan the Sweden universe
source universe.etfs           // all configured ETF universes
```

The precedence rule is simple: the strategy's concrete source wins;
`universe.selected` is the only source that intentionally inherits GUI state.
The host should alert the user if `universe.selected` is used without a current
GUI selection.

### Named liquidity universes

Liquidity is an eligibility property of an instrument, not a signal on the
candle that happens to match a strategy. Define it once at program level, then
use the resulting named universe from one or more strategies:

```dsl
universe xetra_liquid {
  from universe.xetra
  require liquidity {
    avg_turnover(20) >= 1_000_000
    median_turnover(20) >= 500_000
    active_sessions(20) >= 15
    active_sessions(5) >= 3
  }
}

strategy ha_breakout {
  source universe.xetra_liquid
  candles timeframe "1d" as heikin_ashi
  scan latest

  candle green { when => is_green && rsi(14) > 50 }
  entrystruct { green }
  exitstruct { pass }
}
```

`turnover` is `close × volume` in the listing currency. The host evaluates all
`require liquidity` clauses from finalized OHLCV history before it evaluates a
strategy. A ticker must satisfy every clause. This deliberately avoids putting
an instrument-quality rule inside a candle definition, which must remain a
predicate about one focal candle.

`as heikin_ashi` means that `open`, `high`, `low`, `close`, colour, body, and
wicks all refer to the transformed candle that is drawn. There is no mix of
regular OHLC values and Heikin-Ashi visual properties within the rule.

The expression after a candle object's `when =>` is one boolean predicate.
All `&&` clauses therefore apply to the **same candle**. Use an ordered struct
when a pattern needs distinct consecutive candle roles.

DSLX predicates are side-effect free, so the runtime evaluates cheap `&&`
terms and short indicator lookbacks before longer rolling indicators, then
stops at the first false term. Indicator series are cached per ticker, candle
style, source, and period and reused by later conditions and historical
endpoints.

### Normalized indicator slope

Use `slope(fn(a, b, ...), window)` or `slope(expression, window)` for relative change in **percent per candle**:

```dsl
candle rising_trend {
  when => slope(ema(200).close, 20) > 0.05
}
```

EMA and SMA support dot notation to choose the input price:
`ema(200).close`, `ema(20).high`, `ema(20).low`, and `sma(50).open`.
The selector chooses the source for the moving average; it is not the candle's
raw price. For example, `ema(20).high` equals `ema("high", 20)`.
Bare `ema(200)` still defaults to close, and the string-source form remains
supported. Source-selected values also retain `.slope` and candle-region
predicates such as `ema(20).high.body_intersects`.

The formula is `100 * (I[t] / I[t-window] - 1) / window`. EMA period and
slope window are independent. A rise from 100 to 102 over 20 candles gives
`0.10`, meaning 0.10% per candle, not a 10% change. This is arithmetic endpoint
change averaged over the window, not regression or a compounded growth rate.

The expression can use any supported numeric DSL function, including
`ema`, `sma`, `rsi`, `atr`, `volume_ema`, and scalar
`stoch_rsi(...).k` / `.d` values. Examples include `slope(ema("high", 50), 5)`
and `slope(sma(20), 10)`. In an explicit candle scope, use
`setup.slope(setup.ema(200), 20)`. The indicator's own focal candle anchors the
lookback, including when it comes from `previous(...)` or a named pattern member.
Arithmetic expressions are also supported: `slope(ema(20) / ema(50), 10)`,
`slope(ema(20) - sma(50), 5)`, `slope(close, 20)`, or
`slope(window(5).close.average(), 10)`. The entire expression is evaluated at
both endpoints, with candle references shifted together and constants unchanged.
Boolean predicates and EMA bands are not numeric expressions and are rejected.
This supports functions available in DSLX, not arbitrary Python function calls.

The window must be a positive integer. Both endpoint expression values must be
available and finite, and the older value must be nonzero; otherwise that
pattern evaluation produces no match. EMA/SMA with period `p` and window `w`
require at least `p + w` candles. Indicator series are reused from the existing
per-ticker cache, with no extra download or stored slope files.

Daily candles give % per trading session; weekly candles give % per week.
The chosen regular or Heikin-Ashi candle style also applies to the indicator.
Normalization removes constant price/currency scaling; it does not normalize
volatility. For RSI and other oscillators, this is relative percent change in
the oscillator value, not an absolute change in oscillator points.

### Fitted indicator trend

Use `trend(indicator, window)` when both trend direction and consistency matter:

```dsl
candle established_trend {
  when => trend(ema(20), 20).slope_pct > 0.10 && trend(ema(20), 20).r_squared > 0.70
}
```

This fits `log(indicator)` against the trading-session index using every value
from `t-window` through `t`. `slope_pct` is the fitted compounded percentage
change per session, calculated as `100 * (exp(beta) - 1)`. `r_squared` is from
0 to 1 and measures how closely the values follow that fitted trend; a flat
series is explicitly defined as slope `0` with R² `1`.

The fit is trailing and causal: it never uses candles after the focal candle.
The window must be a positive integer, all fitted indicator values must be
finite and positive, and enough history must exist. Otherwise the predicate
does not match. Constant price scaling does not change either measurement.

These three forms are intentionally different: `ema(20).slope` is the legacy
one-candle absolute price change, `slope(ema(20), 10)` is normalized endpoint
change averaged across ten sessions, and `trend(ema(20), 10)` is a log-linear
fit through all eleven observations.

The legacy `indicator.slope` property still returns its one-candle absolute
change. Existing strategies are not automatically converted. Scheduling and
refresh frequency are unchanged.

### Stochastic RSI

`stoch_rsi(14)` uses the standard 14-period RSI, 14-period stochastic window,
and 3/3 smoothing. It exposes the `%K` and `%D` lines as `.k` and `.d`; both
also expose `.slope`:

```dsl
candle momentum_turn {
  when =>
    stoch_rsi(14).k > stoch_rsi(14).d
    && previous.stoch_rsi(14).k <= previous.stoch_rsi(14).d
    && stoch_rsi(14).k < 30
}
```

For nonstandard settings, supply all four periods in RSI, stochastic, K, D
order: `stoch_rsi(14, 14, 3, 3)`. Stochastic RSI is deliberately sensitive;
combining a K/D turn with a region, trend, or candle condition is usually more
useful than testing K alone.

### Adjacent candle patterns

Define named candle objects independently, then place them in an
`entrystruct` or `exitstruct` to give them consecutive time positions. The
definition order has no time meaning. Struct order is oldest to newest, and
the final member is the most recent candle at the scan endpoint:

```dsl
candle setup {
  when => is_red
}

candle recovery {
  when => is_green && low > setup.low
}

candle breakout {
  when => is_green && close > recovery.high
}

entrystruct {
  setup
  recovery
  breakout
  at breakout.close
}
```

For a match ending at candle `t`, that struct binds `setup` to `t-2`,
`recovery` to `t-1`, and `breakout` to `t`. Every member must match its bound
candle. Named objects may reference themselves or earlier members of the same
struct. A missing member or a later/forward reference is rejected while the
program is parsed; DSLX never inserts hidden candles automatically.

Use `any` when one real candle must occupy a structure position without
matching a predicate:

```dsl
entrystruct {
  setup
  any
  breakout
  at breakout.close
}
```

Here `setup`, the unconstrained candle, and `breakout` are three consecutive
candles. Each `any` consumes exactly one candle and may be repeated for a fixed
multi-candle gap. It creates no named binding and therefore cannot be referenced
from a predicate or `at` expression. `pass` remains distinct: it is permitted
only as the complete no-op `exitstruct` and consumes no candle.

Use a named, ordered struct for distinct consecutive roles. `window(n)`
remains useful when one uniform condition applies to a range:

```dsl
candle three_green {
  when => window(3).all(c => c.is_green)
}
entrystruct { three_green }
exitstruct { pass }
```

If the requested prior candle or window is outside available history, the
strategy simply does not match at that point.

### Position-aware exits

Exit candle objects can inspect the price at which the current simulated
position was opened. This lets a strategy express a fixed profit target directly:

```dsl
candle entry_signal { when => is_green }
candle profit_target { when => high >= position.entry_price * 1.03 }

entrystruct { entry_signal at entry_signal.close }
exitstruct { profit_target }
```

`position.entry_price` is available only in an exit candle object while a
position is open. `at entry_signal.close` explicitly declares the entry fill
price; omit `at ...` to retain the default close price. The price expression
can use any property of an entry-pattern candle, such as
`entry_signal.open`, `entry_signal.close`, or an EMA.
It uses the strategy's simulated entry price before transaction costs;
the backtester still applies its configured slippage and commission to fills.

## Result model

```text
Match
  strategy               # strategy definition that emitted this match
  ticker
  candle                 # the exact matched HA candle
  timeframe
  timestamp
  age                    # 0 for the scan endpoint
  values / diagnostics   # optional values used for explanation and ranking

MatchList
  one Match per qualifying ticker/candle pair
```

The screener UI may project a `MatchList` to one row per ticker, normally using
its newest match. A backtest keeps every match because the timestamp and
matched candle are part of its trading history.

When the GUI presents matches, it should render `match.strategy` as a small
strategy badge. A one-match row has one badge. If the UI groups several matches
into one ticker row, it shows one badge for each distinct originating strategy;
it must not arbitrarily pick one and discard the others. Hovering or opening a
row should identify the strategy, timeframe, matched timestamp, and focal
candle values that caused each badge.

## Running, combining, and showing match lists

A strategy declaration is a reusable, pure definition. It does not show a UI
or mutate a global result list while it runs. Calling `run()` evaluates the
strategy against its declared source and returns a `MatchList`.

```dsl
let list1 = ha_breakout.run()
let list2 = lower_wick_reversal.run()

let big_list = list1 + list2
big_list.show()
```

`show()` is a host-output method: in the dashboard it opens or replaces the
results view; in a command-line host it can render a table. It does not change
the matches, so it is deliberately outside the `strategy { ... }` block.

`+` combines match lists in left-to-right order. It retains strategy provenance,
so if the same ticker and candle match two different strategies, the combined
list contains two matches and the UI can explain both. It does not silently
deduplicate by ticker. Explicit display operations can later choose to group or
deduplicate the list, for example `big_list.group_by_ticker().show()`.

The language convention is lower snake case, matching candle properties such
as `is_green` and `upper_wick_ratio`; therefore use `big_list.show()`, rather
than C#-style `bigList.Show()`.

## Why this is preferable to the imperative sketch

The following is the runtime's job, not DSLX source:

```text
new Candle()
new Universe()
new List<Ticker>()
foreach ticker
  foreach candle
    if conditions
      add ticker
```

It also hides two key requirements: which candles are eligible, and which
candle generated the signal. The declarative form makes both explicit while
remaining centered on the candle the trader sees.

## Open implementation questions

- Whether `scan latest` is the default, or must always be declared.
- Exact indicator API: source-aware `candle.ema("high", 20)` is clearer than
  names such as `ema_high(20)`, because it retains the focal candle as the
  owner of the value.
- A single indicator line uses entity-first geometry predicates.
  `.body_intersects`, `.upper_wick_intersects`, and
  `.lower_wick_intersects` test intersection. `.body_over`, `.body_under`,
  `.candle_over`, and `.candle_under` test whether the complete body or candle
  (including wicks) lies strictly on one side of the line. Negate a predicate
  with `!` when the relationship must not hold.
- Candle wick geometry can be read directly with `.has_upper_wick`,
  `.has_lower_wick`, `.has_both_wicks`, `.has_only_upper_wick`,
  `.has_only_lower_wick`, and `.is_wickless`. These predicates ignore
  negligible floating-point differences that would not form a visible wick.
- A two-EMA channel can use independent sources and periods. The inclusive
  `.body_within` predicate requires both `open` and `close` to lie inside the
  channel, while `.candle_within` also requires both wicks to lie inside it:
  `ema("high", 20, "low", 20).body_within` and
  `ema("high", 20, "low", 20).candle_within`.
- `.slope` is one-bar absolute change; `slope(indicator, window)` is normalized
  percent change per candle, as defined above.
- How matches are ranked and de-duplicated when a screener needs one result per
  ticker.
