"""Resumable, fixed-size chunks of independent Kronos paths."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator

import numpy as np

from ETF_screener.kronos_forecast_cache import ForecastCache


def iter_path_chunks(
    forecast_id: str,
    seed: int,
    chunk_size: int,
    total_paths: int,
    generate: Callable[[int, int], np.ndarray],
    cache: ForecastCache,
) -> Iterator[tuple[np.ndarray, bool]]:
    """Yield saved or newly sampled chunks, committing each before returning it.

    The caller must identify the frozen inputs, model and runtime in forecast_id.
    Whole chunks keep a stable random stream when the path budget increases.
    """
    if chunk_size <= 0 or total_paths <= 0 or total_paths % chunk_size:
        raise ValueError("Path budget must be a positive multiple of chunk size")

    for index in range(total_paths // chunk_size):
        identity = f"kronos-chunk-v1:{forecast_id}:{seed}:{chunk_size}:{index}"
        digest = hashlib.sha256(identity.encode("utf-8")).digest()
        key = digest.hex()
        saved = cache.get(key, chunk_size)
        if saved is not None:
            yield saved, True
            continue
        chunk_seed = int.from_bytes(digest[:8], "little")
        prices = np.asarray(generate(chunk_size, chunk_seed))
        if prices.shape != (chunk_size, 3):
            raise ValueError(f"Expected {chunk_size} path summaries, got shape {prices.shape}")
        cache.put(key, prices)
        yield prices, False
