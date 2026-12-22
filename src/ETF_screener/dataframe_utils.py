"""Helpers for combining tabular research results."""

from __future__ import annotations

import pandas as pd


def concat_frames(parts: list[pd.DataFrame]) -> pd.DataFrame:
    """Concatenate rows without letting empty or all-NA columns set dtypes."""
    if not parts:
        return pd.DataFrame()

    columns = list(dict.fromkeys(column for part in parts for column in part.columns))
    populated = [
        part.dropna(axis=1, how="all") for part in parts if not part.empty
    ]
    if not populated:
        return pd.DataFrame(columns=columns)
    return pd.concat(populated, ignore_index=True).reindex(columns=columns)
