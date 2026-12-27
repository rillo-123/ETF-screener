"""Shared compression DNA and circular-hose swarm backtest rules."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from decimal import Decimal
import json
import math
from pathlib import Path
import re

import numpy as np
import pandas as pd

from ETF_screener.dslx import CandleSeries, DSLXInterpreter, InsufficientHistory, _match_pattern


ROOT = Path(__file__).resolve().parents[2]
STRATEGY = ROOT / "strategies/dslx/ha_compression_breakout.dslx"
MUTATION_SETTINGS = ROOT / "config/backtests/viral-swarm-evolution.json"
HOSE_SETTINGS = ROOT / "config/backtests/viral-swarm-hose.json"
FOUNDERS = 200

PARAMETERS = {
    "atr_min_pct": (6, 0, 100),
    "volume_multiple": (1.4, 0, None),
    "rsi_floor": (50, 0, 100),
    "ema_slope_floor": (-0.05, None, None),
    "scan_sessions": (3, 1, None),
}


def render_strategies(config):
    original = STRATEGY.read_text(encoding="utf-8")
    if "baseline" in config:
        raise ValueError("The saved DSLX file supplies the baseline")
    for label, overrides in {"baseline": {}, **config}.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*", label) or overrides.keys() - PARAMETERS.keys():
            raise ValueError(f"{label}: invalid variant name or unknown strategy parameter")
        values = {key: overrides.get(key, spec[0]) for key, spec in PARAMETERS.items()}
        for key, value in values.items():
            _, minimum, maximum = PARAMETERS[key]
            if (type(value) not in (int, float) or not math.isfinite(value)
                    or (minimum is not None and value < minimum)
                    or (maximum is not None and value > maximum)):
                raise ValueError(f"{label}: invalid value for {key}")
        if type(values["scan_sessions"]) is not int or values["volume_multiple"] <= 0:
            raise ValueError(f"{label}: scan_sessions must be an integer and volume_multiple positive")
        atr_fraction = Decimal(str(values["atr_min_pct"])) / 100
        source = original
        replacements = {
            "atr(14) / close >= 0.06": f"atr(14) / close >= {atr_fraction:f}",
            'volume > compression.volume * 1.4': f"volume > compression.volume * {Decimal(str(values['volume_multiple'])):f}",
            "rsi(21) > 50": f"rsi(21) > {Decimal(str(values['rsi_floor'])):f}",
            'slope(ema("close", 50), 20) > -0.05': f'slope(ema("close", 50), 20) > {Decimal(str(values["ema_slope_floor"])):f}',
            "scan within 3 candles": f"scan within {values['scan_sessions']} candles",
        }
        for old, new in replacements.items():
            if source.count(old) != 1:
                raise ValueError(f"Saved compression strategy no longer contains {old!r} exactly once")
            source = source.replace(old, new)
        DSLXInterpreter.from_program(source)
        yield label, values, source


TRAIT_NAMES = ("atr_min_pct", "volume_multiple", "rsi_floor", "ema_slope_floor", "scan_sessions")
FOUNDER = (2,) * len(TRAIT_NAMES)
FEATURES = ["signal_date", "ticker", "atr_fraction", "volume", "compression_volume", "rsi",
            "ema_slope", "candles_since_breakout"]


def load_mutation_settings(path):
    settings = json.loads(path.read_text(encoding="utf-8-sig"))
    chance = settings["mutation_probability"]
    factors = {"ema_slope_floor": 0, "scan_sessions": 0, **settings["mutation_factors"]}
    if type(chance) not in (int, float) or not 0 <= chance <= 1:
        raise ValueError("Mutation probability must be between zero and one.")
    if set(factors) != set(TRAIT_NAMES):
        raise ValueError("Mutation factors must match the supported DSLX parameters.")
    traits = {}
    for name in TRAIT_NAMES:
        factor = factors[name]
        if type(factor) not in (int, float) or not np.isfinite(factor) or factor < 0:
            raise ValueError(f"{name} mutation factor must be finite and nonnegative.")
        if name == "scan_sessions" and not float(factor).is_integer():
            raise ValueError("The scan window changes in whole candles.")
        founder, minimum, maximum = PARAMETERS[name]
        step = Decimal(str(factor))
        convert = int if name == "scan_sessions" else float
        levels = [convert(Decimal(str(founder)) + step * offset) for offset in range(-2, 3)]
        if ((minimum is not None and levels[0] < minimum) or (maximum is not None and levels[-1] > maximum)
                or (name == "volume_multiple" and levels[0] <= 0)):
            raise ValueError(f"{name} mutation factor exceeds the supported trait range.")
        traits[name] = levels
    return {**settings, "mutation_factors": factors}, traits


def parameters(genome, traits):
    return {name: traits[name][index] for name, index in zip(TRAIT_NAMES, genome)}


def matching_rows(features, genome, traits):
    atr, volume, rsi, slope, scan = parameters(genome, traits).values()
    return features.loc[
        features.atr_fraction.ge(atr / 100)
        & features.volume.gt(features.compression_volume * volume)
        & features.rsi.gt(rsi)
        & features.ema_slope.gt(slope)
        & features.candles_since_breakout.lt(scan)
    ]


def feature_rows(ticker, frame, days, source, warmup, minima, scan):
    endpoints = pd.DatetimeIndex(frame.Date).get_indexer(days)
    if not (endpoints >= warmup).any():
        return []
    interpreter = DSLXInterpreter.from_program(source)
    strategy = interpreter.strategy
    series = CandleSeries(frame, style=strategy.candle_style)
    eligible = interpreter._historical_universe_mask(frame).to_numpy()
    query = {endpoint: day.date().isoformat() for day, endpoint in zip(days, endpoints)
             if endpoint >= warmup and eligible[endpoint]}
    if not query:
        return []
    close = series._source_series("close")
    open_ = series._source_series("open")
    volume = series._source_series("volume")
    atr = series._indicator_series("atr", "close", 14) / close
    rsi = series._indicator_series("rsi", "close", 21)
    # These are necessary clauses of the loosest DSLX variant. The interpreter
    # still checks the complete candle structure at each surviving endpoint.
    possible = (
        close.gt(open_) & open_.gt(open_.shift())
        & atr.ge(minima["atr_min_pct"] / 100)
        & rsi.gt(minima["rsi_floor"])
        & volume.gt(volume.shift() * minima["volume_multiple"])
    ).to_numpy()
    indices = sorted({index for endpoint in query
                      for index in range(max(1, endpoint - scan + 1), endpoint + 1)
                      if possible[index]})
    rows = []
    for index in indices:
        try:
            matched, _, _ = _match_pattern(strategy, strategy.entry_struct, series, index)
        except InsufficientHistory:
            continue
        if matched:
            candle = series.candle_at(index)
            slope = candle.slope(candle.ema("close", 50), 20)
            values = atr.iat[index], volume.iat[index], volume.iat[index - 1], rsi.iat[index], slope
            for endpoint in range(index, index + scan):
                if endpoint in query:
                    rows.append((query[endpoint], ticker, *values, endpoint - index))
    return rows


@dataclass(frozen=True)
class SwarmRules:
    initial_virus_energy: float
    reproduction_energy_threshold: float
    child_energy: float
    attached_rent_per_session: float
    max_births_per_parent_per_session: int
    attached_energy_model: str
    host_capacities_to_test: list[int]
    mutation_enabled: bool

    def validate(self):
        if self.attached_energy_model != "close_to_close_price_return" or self.mutation_enabled:
            raise ValueError("This replay uses percentage price returns and a shared, fixed genome.")
        energy = (self.initial_virus_energy, self.reproduction_energy_threshold,
                  self.child_energy, self.attached_rent_per_session)
        if not np.isfinite(energy).all() or not (
            self.initial_virus_energy > 0 and self.reproduction_energy_threshold > self.child_energy > 0
            and self.attached_rent_per_session >= 0
            and type(self.max_births_per_parent_per_session) is int
            and self.max_births_per_parent_per_session > 0
        ):
            raise ValueError("Invalid energy, rent, or reproduction settings.")
        capacities = self.host_capacities_to_test
        if not capacities or any(type(cap) is not int or cap < 1 for cap in capacities) or len(set(capacities)) != len(capacities):
            raise ValueError("Host capacities must be distinct positive integers.")


@dataclass
class Virus:
    identifier: int
    genome: tuple[int, ...]
    energy: float
    generation: int


def mutate(genome, rng, traits):
    neighbors = []
    for index, value in enumerate(genome):
        levels = traits[TRAIT_NAMES[index]]
        for step in (-1, 1):
            if 0 <= value + step < len(levels) and levels[value + step] != levels[value]:
                neighbors.append(genome[:index] + (value + step,) + genome[index + 1:])
    return neighbors[rng.integers(len(neighbors))] if neighbors else genome


def genome_name(genome):
    return "g" + "".join(map(str, genome))


def evolve(days, closes, eligible, capacity, seed, rules, founders, mutation_rate, traits):
    hose_rng = np.random.default_rng(seed)
    mutation_rng = np.random.default_rng(np.random.SeedSequence([seed, 1]))
    size = closes.shape[1]
    hose = hose_rng.permutation(size)
    positions = np.argsort(hose)
    attached = {}
    last_close = {}
    records = []
    daily = []
    visited = set()

    def create(day, parent=None):
        genome = FOUNDER if parent is None else parent.genome
        if parent is not None and mutation_rate and mutation_rng.random() < mutation_rate:
            genome = mutate(genome, mutation_rng, traits)
        virus = Virus(len(records), genome,
                      rules.initial_virus_energy if parent is None else rules.child_energy,
                      0 if parent is None else parent.generation + 1)
        records.append({
            "virus": virus.identifier, "parent": None if parent is None else parent.identifier,
            "genome": genome_name(genome), "generation": virus.generation, "created": day,
            "ticker_index": None, "death": None, "death_reason": None, "final_energy": None,
        })
        return virus

    for index, (day, quotes) in enumerate(zip(days, closes)):
        queue = [create(day)] if index < founders else []
        births = deaths = 0
        for ticker, residents in list(attached.items()):
            quote = quotes[ticker]
            valid = np.isfinite(quote)
            change = quote / last_close[ticker] if valid else 1.0
            if valid:
                last_close[ticker] = quote
            survivors = []
            for virus in residents:
                virus.energy = virus.energy * change - rules.attached_rent_per_session
                if virus.energy <= 0:
                    records[virus.identifier].update(death=day, death_reason="energy", final_energy=0)
                    deaths += 1
                    continue
                if valid:
                    for _ in range(rules.max_births_per_parent_per_session):
                        if virus.energy < rules.reproduction_energy_threshold:
                            break
                        virus.energy -= rules.child_energy
                        queue.append(create(day, virus))
                        births += 1
                survivors.append(virus)
            if survivors:
                attached[ticker] = survivors
            else:
                del attached[ticker]
                del last_close[ticker]

        by_genome = {}
        admissions = descendant_admissions = descendant_new_hosts = 0
        for virus in queue:
            if virus.genome not in by_genome:
                by_genome[virus.genome] = sorted(
                    positions[ticker] for ticker in eligible(virus.genome).get(day, ())
                    if np.isfinite(quotes[ticker])
                )
            stops = [stop for stop in by_genome[virus.genome] if len(attached.get(hose[stop], ())) < capacity]
            if not stops:
                records[virus.identifier].update(death=day, death_reason="lap", final_energy=virus.energy)
                continue
            start = int(hose_rng.integers(size))
            stop = stops[bisect_left(stops, start) % len(stops)]
            ticker = hose[stop]
            attached.setdefault(ticker, []).append(virus)
            last_close[ticker] = quotes[ticker]
            records[virus.identifier]["ticker_index"] = int(ticker)
            admissions += 1
            if virus.generation:
                descendant_admissions += 1
                descendant_new_hosts += int(ticker not in visited)
            visited.add(ticker)

        living = [virus for residents in attached.values() for virus in residents]
        daily.append({
            "date": day, "founders": int(index < founders), "births": births,
            "attached_deaths": deaths, "failed_laps": len(queue) - admissions,
            "attachments": admissions, "descendant_attachments": descendant_admissions,
            "descendant_new_hosts": descendant_new_hosts, "population": len(living),
            "descendants_alive": sum(virus.generation > 0 for virus in living),
            "distinct_hosts": len(visited), "living_genomes": len({virus.genome for virus in living}),
        })

    for residents in attached.values():
        for virus in residents:
            records[virus.identifier]["final_energy"] = virus.energy
    return pd.DataFrame(daily), pd.DataFrame(records)
