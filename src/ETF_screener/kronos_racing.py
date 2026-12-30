"""Finite-stage top-k selection for Bernoulli forecast outcomes."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass


@dataclass
class Candidate:
    symbol: str
    paths: int = 0
    hits: int = 0
    profit_hits: int = 0
    lower: float = 0.0
    upper: float = 1.0
    status: str = "contender"

    @property
    def score(self) -> float:
        return self.hits / self.paths


def bernoulli_bounds(hits: int, paths: int, error: float) -> tuple[float, float]:
    """Invert the two one-sided binomial Chernoff bounds."""
    estimate = hits / paths
    margin = math.log(2 / error) / paths

    def divergence(probability: float) -> float:
        value = estimate * math.log(estimate / probability) if hits else 0.0
        if hits < paths:
            value += (1 - estimate) * math.log((1 - estimate) / (1 - probability))
        return value

    lower = 0.0
    if hits:
        inside = estimate
        for _ in range(40):
            midpoint = (lower + inside) / 2
            if divergence(midpoint) > margin:
                lower = midpoint
            else:
                inside = midpoint

    upper = 1.0
    if hits < paths:
        inside = estimate
        for _ in range(40):
            midpoint = (inside + upper) / 2
            if divergence(midpoint) > margin:
                upper = midpoint
            else:
                inside = midpoint

    return lower, upper


def rank_candidates(
    symbols: Sequence[str],
    stages: Sequence[int],
    top_k: int,
    error: float,
    sample: Callable[[str, int], tuple[int, int]],
) -> list[Candidate]:
    """Refine contenders at predetermined looks with simultaneous coverage."""
    if not symbols or len(set(symbols)) != len(symbols) or not 1 <= top_k <= len(symbols):
        raise ValueError("Provide unique candidates and a valid top-k")
    if not stages or list(stages) != sorted(set(stages)) or stages[0] <= 0 or not 0 < error < 1:
        raise ValueError("Provide increasing stages and an error rate between zero and one")
    per_look_error = error / (len(symbols) * len(stages))
    candidates = [Candidate(symbol) for symbol in sorted(symbols)]
    for paths in stages:
        for candidate in candidates:
            if candidate.status != "contender":
                continue
            hits, profit_hits = sample(candidate.symbol, paths)
            if not (candidate.hits <= hits <= candidate.hits + paths - candidate.paths
                    and candidate.profit_hits <= profit_hits
                    <= candidate.profit_hits + paths - candidate.paths):
                raise ValueError(f"{candidate.symbol} did not return valid cumulative counts")
            candidate.paths = paths
            candidate.hits = hits
            candidate.profit_hits = profit_hits
            candidate.lower, candidate.upper = bernoulli_bounds(hits, paths, per_look_error)

        for candidate in candidates:
            if candidate.status != "contender":
                continue
            competitors = [other for other in candidates if other is not candidate]
            if sum(other.lower > candidate.upper for other in competitors) >= top_k:
                candidate.status = "eliminated"
            elif sum(other.upper >= candidate.lower for other in competitors) < top_k:
                candidate.status = "confirmed"
        if all(candidate.status != "contender" for candidate in candidates):
            break

    return sorted(candidates, key=lambda row: (
        {"confirmed": 0, "contender": 1, "eliminated": 2}[row.status],
        -row.score,
        row.symbol,
    ))
