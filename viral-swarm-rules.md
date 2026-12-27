# Viral swarm rules

## Hosts and DNA

- A ticker is a potential host. Its price follows the historical market data independently of any viruses attached to it.
- Each virus has its own DNA, expressed as a DSLX rule. To attach, it must independently match the ticker and find an open slot.
- A host can hold up to the configured number of residents. Identical and different genomes can share it. The DNA of the existing residents has no role in deciding whether a new virus can attach.

## The soup and circular hose

- The **soup** is a first-in, first-out queue of free viruses. Each child joins the back of the queue at birth.
- The **hose** is a circular array containing every ticker in the replay universe, once each, in an arbitrary order. A virus picks a random starting index, checks tickers in order, and wraps around until it has checked at most one full circuit.
- The virus attaches to the first ticker that matches its DSLX DNA and has room. It evaluates matches using the data available at that session's close. A mismatch, a full host, or a ticker without a usable bar sends it on to the next ticker. A virus that completes its one lap without attaching dies.
- Run the entire queue once per market session when it is nonempty. Update existing hosts and enqueue newborns before the hose runs. A virus that attaches during the run can first reproduce on the next session.

## Attached viruses

- Every virus starts with **100 monetary units of energy**.
- Attaching at the close is equivalent to investing the virus's current energy in the ticker at that close. From the next session onward, each attached virus gets the ticker's full close-to-close percentage price return, applied to its own current energy. Before rent, `new energy = current energy × (current close / previous close)`. For example, 100 units become 130 after a 30% rise or 70 after a 30% fall. Residents of the same host each get the full percentage move.
- Each attached virus pays rent once per market session, including flat and rising sessions. The starting backtest value is **0.5 units per session** and is configurable. Free viruses pay no rent. Apply the price move and rent before checking for death or reproduction. A virus whose energy reaches zero dies and frees its slot before the hose runs.

## Reproduction

- After the daily energy update, a resident with **at least 200 units** spawns a child. The parent transfers **100 units** to the child and keeps the remaining energy. Each resident can spawn at most one child per session in the first backtest.
- Each birth is asexual. The child inherits the DSLX rule of one parent and immediately joins the back of the soup queue for that session's hose run. With mutation enabled, a child can inherit a small bounded change to a parameter such as ATR, volume, or RSI.

## Open settings

The host capacity and any effect of crowding on reproduction are undecided. The tentative rent and the energy settings are recorded in [the backtest JSON](config/backtests/viral-swarm-hose.json).

## Proposed hose backtest

- Use DSLX compression breakout as the starting genome. Compare a one-resident cap with a three-resident cap using the same stock-only history, starting population, reproduction rules, and random seeds. Start with mutation disabled to measure the effect of sharing a host.
- Track distinct hosts, failed laps, births, and the share of the total population held by the busiest tickers. This shows whether extra slots help the swarm reach more tickers or concentrate it on a few hosts.
- Compare swarm-prioritized entries with plain DSLX compression-breakout entries on the same dates, with the same position sizing and exits.

## Continuous evolution replay

- Run all four years as one simulation. Carry attached viruses, their energy, and their lineages across year boundaries.
- Allow 200 founders in total. Keep the staggered schedule of one founder per trading session for the first 200 sessions of the entire replay. After session 200, every new virus must be born to a resident. If the population reaches zero after that point, it stays extinct.
- Compare a fixed-genome control with a run that enables small inherited mutations. Both runs use the same founder budget and arrival schedule. Track births, which lineages survive, and which descendants reach new tickers after founder arrivals end.
- The [evolution JSON](config/backtests/viral-swarm-evolution.json) sets a mutation factor for each property. A factor is the size of one step in that property’s own units. The steps are 0.5 percentage points for the ATR floor, 0.1 for the volume multiplier, 2 points for the RSI floor, 0.025 percentage points per candle for the EMA slope floor, and one candle for the signal lookback. A factor of zero freezes that property. When a birth mutates, the child takes one allowed step in one property. Each property can move up to two steps from its founder value.
- The founder scans for the two-candle pattern ending within the last three candles. A lookback mutation changes how long a match remains eligible for attachment. The pattern still uses two consecutive Heikin-Ashi candles.

Open **Backtester → Swarm** to run this comparison on the app's local Nasdaq stock history.
