import numpy as np
import pandas as pd

from process_status import StatusProcessor


def make_processor(status_pod=None):
    if status_pod is None:
        status_pod = pd.DataFrame(
            {"POD_CODE": pd.Series(dtype="string"), "Status POD Update": pd.Series(dtype="string")}
        )
    return StatusProcessor(status_pod_df=status_pod)


def test_load_data_retains_duplicate_and_blank_awbs(tmp_path):
    csv_path = tmp_path / "status.csv"
    csv_path.write_text("AWB,VALUE\nA,1\nA,2\n,3\n,4\n", encoding="utf-8")

    result = make_processor().load_data(str(csv_path))

    assert len(result) == 4
    assert result["AWB"].isna().sum() == 2


def test_merge_status_pod_uses_exact_keys_and_expands_duplicate_matches():
    status_pod = pd.DataFrame(
        {
            "POD_CODE": ["X", " X ", " X "],
            "Status POD Update": ["wrong", "first", "second"],
        }
    )
    source = pd.DataFrame({"NEWCODING": [" X "], "IREG_CODE": [np.nan]})

    result = make_processor(status_pod).merge_status_pod(source)

    assert result["Status POD Update"].tolist() == ["first", "second"]
    assert result["Status Irregularity"].isna().all()
