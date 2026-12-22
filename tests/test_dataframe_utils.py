import warnings

import pandas as pd

from ETF_screener.dataframe_utils import concat_frames


def test_concat_frames_preserves_columns_without_dtype_warning():
    first = pd.DataFrame({"value": [None], "optional": [None]})
    second = pd.DataFrame({"value": [2.5], "optional": ["ready"]})
    empty = pd.DataFrame(columns=["value", "optional", "unused"])

    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        result = concat_frames([first, empty, second])

    assert result.columns.tolist() == ["value", "optional", "unused"]
    assert result["value"].dtype == "float64"
    assert pd.isna(result["value"].iloc[0])
    assert result["value"].iloc[1] == 2.5
    assert result["optional"].iloc[1] == "ready"
    assert result["unused"].isna().all()
