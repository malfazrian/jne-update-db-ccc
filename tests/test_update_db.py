import pandas as pd

from update_db import new_processed_rt_frame


def test_new_processed_rt_frame_returns_fresh_empty_dataframe():
    first = new_processed_rt_frame()
    second = new_processed_rt_frame()
    first["x"] = [1]

    assert isinstance(second, pd.DataFrame)
    assert second.empty
