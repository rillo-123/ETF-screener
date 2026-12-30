import numpy as np
import pytest

from ETF_screener.kronos_forecast_cache import ForecastCache
from ETF_screener.kronos_sampling import iter_path_chunks


def test_resume_reuses_prefix_and_samples_only_new_chunks(tmp_path):
    cache = ForecastCache(tmp_path / "samples.sqlite3")
    calls = []

    def generate(count, seed):
        calls.append(seed)
        return np.random.default_rng(seed).random((count, 3))

    run = iter_path_chunks("frozen-inputs", 77, 4, 8, generate, cache)
    first, reused = next(run)
    assert not reused
    run.close()
    extension = list(iter_path_chunks("frozen-inputs", 77, 4, 12, generate, cache))
    assert [reused for _, reused in extension] == [True, False, False]
    np.testing.assert_array_equal(first, extension[0][0])
    assert len(set(calls)) == 3

    cold_cache = ForecastCache(tmp_path / "cold.sqlite3")
    cold = list(iter_path_chunks("frozen-inputs", 77, 4, 12, generate, cold_cache))
    np.testing.assert_array_equal(
        np.concatenate([prices for prices, _ in extension]),
        np.concatenate([prices for prices, _ in cold]),
    )


def test_different_input_seed_and_chunking_do_not_share_samples(tmp_path):
    cache = ForecastCache(tmp_path / "samples.sqlite3")

    def generate(count, seed):
        return np.random.default_rng(seed).random((count, 3))

    for identity, seed, size in [
        ("prices-v1", 1, 4), ("prices-v2", 1, 4), ("prices-v1", 2, 4),
        ("prices-v1", 1, 2),
    ]:
        _, reused = next(iter_path_chunks(identity, seed, size, size, generate, cache))
        assert not reused


def test_bad_chunk_does_not_get_saved(tmp_path):
    cache = ForecastCache(tmp_path / "samples.sqlite3")
    with pytest.raises(ValueError, match="positive multiple"):
        list(iter_path_chunks("input", 1, 4, 5, lambda *_: None, cache))
    with pytest.raises(ValueError, match="path summaries"):
        list(iter_path_chunks("input", 1, 4, 4, lambda *_: np.zeros((3, 3)), cache))
    result = list(iter_path_chunks("input", 1, 4, 4, lambda *_: np.ones((4, 3)), cache))
    assert not result[0][1]
