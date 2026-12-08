import pandas as pd

from template_saver import TemplateSaver


def test_deduplicate_keeps_close_row_over_earlier_open():
    df = pd.DataFrame({
        "AWB": ["A1", "A1", "A2"],
        "STATUS_POD_UPDATE": ["On Process", "Success", "On Process"],
        "COL": ["first-open", "close", "only"],
    })
    result, removed = TemplateSaver.deduplicate_awb(df, status_column="STATUS_POD_UPDATE")
    assert removed == 1
    assert result["COL"].tolist() == ["close", "only"]


def test_deduplicate_keeps_empty_awb_rows():
    df = pd.DataFrame({
        "AWB": ["", "", "B1"],
        "STATUS_POD_UPDATE": ["On Process", "Success", "On Process"],
    })
    result, removed = TemplateSaver.deduplicate_awb(df, status_column="STATUS_POD_UPDATE")
    assert removed == 0
    assert len(result) == 3


def test_deduplicate_returns_same_frame_when_unique():
    df = pd.DataFrame({
        "AWB": ["A1", "A2"],
        "STATUS_POD_UPDATE": ["On Process", "Success"],
    })
    result, removed = TemplateSaver.deduplicate_awb(df, status_column="STATUS_POD_UPDATE")
    assert removed == 0
    assert result is df
