import math

import pytest

from ETF_screener.kronos_racing import bernoulli_bounds, rank_candidates


def test_bounds_include_uncertainty_at_zero_and_all_hits():
    assert bernoulli_bounds(0, 64, .001)[0] == 0
    assert 0 < bernoulli_bounds(0, 64, .001)[1] < .2
    assert .8 < bernoulli_bounds(64, 64, .001)[0] < 1
    assert bernoulli_bounds(64, 64, .001)[1] == 1


@pytest.mark.parametrize("probability", [.01, .1, .3, .5, .9, .99])
def test_fixed_stage_coverage(probability):
    paths = 32
    error = .01
    missed = 0.0
    for hits in range(paths + 1):
        lower, upper = bernoulli_bounds(hits, paths, error)
        if not lower <= probability <= upper:
            missed += math.comb(paths, hits) * probability**hits * (1 - probability)**(paths - hits)
    assert missed <= error


def test_clear_losers_and_winners_need_no_refinement():
    symbols = [f"A{i:02}" for i in range(24)]
    winners = set(symbols[:20])

    def sample(symbol, paths):
        assert paths == 16
        return (paths if symbol in winners else 0), 0

    result = rank_candidates(symbols, [16, 32], 20, .05, sample)
    assert {row.symbol for row in result[:20]} == winners
    assert all(row.status == "confirmed" for row in result[:20])
    assert all(row.status == "eliminated" for row in result[20:])


def test_noisy_cutoff_keeps_zero_hit_candidates_in_contention():
    symbols = [f"A{i:02}" for i in range(21)]
    calls = []

    def sample(symbol, paths):
        calls.append((symbol, paths))
        return (paths - 16 if symbol == "A20" and paths > 16 else 0), 0

    result = rank_candidates(symbols, [16, 32], 20, .05, sample)
    assert len(calls) == 42
    assert result[0].symbol == "A20"
    assert all(row.status == "contender" for row in result)
