import numpy as np
import pandas as pd
import pytest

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


def revision_source(**overrides):
    values = {
        "DATE_RUNSHEET": pd.Timestamp("2026-07-20 12:34"),
        "TGL_TARIK_REPORT": pd.Timestamp("2026-07-23 08:00"),
        "Status POD Update": np.nan,
        "CEK_MANIFEST": "Un Manifest",
        "Status Receiving": "Receiving",
        "AWB_CANCEL": np.nan,
        "NEWCODING": "ABC",
        "Status Irregularity": np.nan,
        "RUNSHEET_NO": np.nan,
        "MANIFEST_TRANSIT_SUBAGEN_NO": np.nan,
        "CONFIRM_SHIPMENT_UNDEL": np.nan,
        "INBOUND_MANIFEST": np.nan,
        "TRANSIT_MANIFEST_DATE": pd.NaT,
    }
    values.update(overrides)
    return pd.DataFrame([values])


def test_status_origin_requires_null_awb_cancel():
    result = make_processor().apply_revisions(
        revision_source(AWB_CANCEL="N")
    )

    assert pd.isna(result.loc[0, "Status_Update"])


def test_cl1_status_can_be_revised_to_problem_xray():
    result = make_processor().apply_revisions(
        revision_source(
            **{
                "Status POD Update": "Auto Closed Origin (CL1)",
                "Status Irregularity": "Tidak Lolos X-Ray",
            }
        )
    )

    assert result.loc[0, "Status_Update"] == "Problem X-Ray"


@pytest.mark.parametrize(
    ("transit_date", "expected"),
    [
        (pd.Timestamp("2026-07-22"), "On Forward Destination (Origin)"),
        (pd.NaT, "On Forward Destination (Uninbound)"),
    ],
)
def test_final_on_forward_revision(transit_date, expected):
    result = make_processor().apply_revisions(
        revision_source(
            **{
                "Status POD Update": "On Forward Destination",
                "TRANSIT_MANIFEST_DATE": transit_date,
            }
        )
    )

    assert result.loc[0, "Status_Update"] == expected


def test_revision_comparisons_do_not_mutate_source_columns():
    date_runsheet = pd.Timestamp("2026-07-20 12:34")
    report_date = pd.Timestamp("2026-07-23 08:00")
    result = make_processor().apply_revisions(
        revision_source(
            **{
                "DATE_RUNSHEET": date_runsheet,
                "TGL_TARIK_REPORT": report_date,
                "Status POD Update": "Success",
            }
        )
    )

    assert result.loc[0, "DATE_RUNSHEET"] == date_runsheet
    assert result.loc[0, "TGL_TARIK_REPORT"] == report_date
    assert pd.isna(result.loc[0, "CONFIRM_SHIPMENT_UNDEL"])


def status_columns_source(**overrides):
    values = {
        "ORIGIN": "CGK10000",
        "DEST": "BKS21206",
        "TGL_ENTRY": pd.Timestamp("2026-10-29"),
        "RECEIVING": "X",
        "HBAG_NO": np.nan,
        "CODING": "C01",
        "IREG_MANIFEST": np.nan,
        "OUTBOUND_MANIFEST": "X",
        "HVO_NO": np.nan,
        "INBOUND_MANIFEST": "X",
        "PRA_RUNSHEET_NO": np.nan,
        "MANIFEST_INBOUND_SUBAGEN_NO": np.nan,
        "MANIFEST_TRANSIT_SUBAGEN_NO": np.nan,
        "NO_CNOTE_FW": np.nan,
        "HVI_NO": np.nan,
        "CODING_STATUS_FW": "R25",
    }
    values.update(overrides)
    return pd.DataFrame([values])


def test_newcoding_keeps_claim_codes_ahead_of_fw_coding():
    result = make_processor().add_status_columns(status_columns_source())

    assert result.loc[0, "NEWCODING"] == "C01"


def test_newcoding_still_uses_fw_coding_for_other_pod_codes():
    result = make_processor().add_status_columns(
        status_columns_source(CODING="P01", CODING_STATUS_FW="R25")
    )

    assert result.loc[0, "NEWCODING"] == "R25"


@pytest.mark.parametrize(
    ("coding", "expected"),
    [
        ("C01", "Claim Missing"),
        ("C02", "Claim Damage"),
    ],
)
def test_claim_coding_overrides_fw_and_un_runsheet_status(coding, expected):
    result = make_processor().apply_revisions(
        revision_source(
            CODING=coding,
            CODING_STATUS_FW="RFI",
            **{"Status POD Update": "Rejection Return"},
        )
    )

    assert result.loc[0, "Status_Update"] == expected


def test_clean_columns_reorders_without_dropping_unlisted_columns():
    source = pd.DataFrame(
        columns=[
            "EXTRA",
            "Status_Update",
            "AWB",
            "Revisi Irreg",
            "Revisi OFD",
            "NEWCODING",
        ]
    )

    result = make_processor().clean_columns(source)

    assert result.columns.tolist() == ["AWB", "Status_Update", "EXTRA"]
