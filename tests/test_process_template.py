import numpy as np
import pandas as pd
import pytest
import re
from pathlib import Path
from openpyxl import load_workbook

from process_template import TemplateProcessor


def processor():
    return TemplateProcessor(pd.DataFrame(), pd.DataFrame(), "unused.xlsx")


def awb_source(**overrides):
    values = {
        "DEST": "CGK10000",
        "DATE_1ST_ATTEMPT": pd.NaT,
        "Status_Update": "Success",
        "TGL_RECEIVED": pd.Timestamp("2023-01-02"),
        "RESULT_LAST_ATTEMPT": " U01 ",
        "RESULT_2ND_ATTEMPT": np.nan,
        "RESULT_1ST_ATTEMPT": np.nan,
        "TGL_ENTRY": pd.Timestamp("2023-01-01"),
        "COD_FLAG": "N",
        "ID_ACCOUNT": "A1",
        "USER_CONNOTE": "USER1",
        "CODING": " C1 ",
    }
    values.update(overrides)
    return pd.DataFrame([values])


def test_process_awb_uses_exact_duplicate_expanding_lookups_and_shipper_mapping():
    zona = pd.DataFrame({
        "DEST": ["CGK10000"], "3 LC": ["CGK"], "NAMA KAB/KOTA 2": ["Jakarta"],
        "REGION": ["Regional Jakarta"], "ZONA": ["A"],
    })
    undel = pd.DataFrame({
        "Coding Undel": ["U01", " U01 ", " U01 "],
        "Remark_English": ["wrong", "first", "second"],
    })
    shipper = pd.DataFrame({
        "CUST_ID_2": ["A1"], "CUST_NAME_GROUPING": ["Group"],
        "INDUSTRI_NEW": ["Bank"], "CUST_GROUP": ["BANK BCA"],
        "PIC_NAME_NEW RELATION": ["PIC"], "PIC SUPPORT DATA": ["Support"],
        "CATEGORY": ["Cat"], "REFERENCE CUST CCC": ["Ref"],
    })
    users = pd.DataFrame({"USER ID": ["USER1"], "UNIT": ["CCC"], "DEPT": ["OPS"]})
    pod = pd.DataFrame({"CODE": ["C1", " C1 "], "CATEGORY": ["wrong", "right"]})

    result = processor().process_awb(awb_source(), zona, undel, shipper, users, pod)

    assert result["REASON RETURN"].tolist() == ["first", "second"]
    assert result["STATUS_VERSI_CCC"].tolist() == ["right", "right"]
    assert result["CUST_INDUSTRY"].tolist() == ["Bank", "Bank"]
    assert result["BIG_GROUPING_CUST"].tolist() == ["BANK BCA", "BANK BCA"]
    assert result["PERIODE_WEEK"].tolist() == ["WEEK 1", "WEEK 1"]

    # Missing dates promote .dt.month/year to float unless nullable integers
    # are used; the valid row must never become 9.0.September 2026.0.
    mixed = pd.concat([
        awb_source(TGL_ENTRY=pd.Timestamp("2026-09-14")),
        awb_source(TGL_ENTRY=pd.NaT),
    ], ignore_index=True)
    mixed_result = processor().process_awb(mixed, zona, undel, shipper, users, pod)
    assert mixed_result.loc[mixed_result["TGL_ENTRY"].notna(), "PERIODE"].tolist() == ["9.September 2026"] * 2
    assert mixed_result.loc[mixed_result["TGL_ENTRY"].isna(), "PERIODE"].isna().all()


def posisi_source():
    return pd.DataFrame({
        "Status": ["RT Final", "Non RT"],
        "Posisi after RT": ["Destination", "Origin"],
        "Posisi after RT2": ["Destination Return", "Origin"],
        "GROUPING_OTS": ["Open", "Closed"],
    })


def last_status_zona():
    return pd.DataFrame({
        "DEST": ["CGK10000", "SUB10000"], "3 LC": ["CGK", "SUB"],
        "REGION": ["Jakarta", "Jatim"], "ZONA": ["A", "B"],
    })


def merge_awb(key="RT1"):
    return pd.DataFrame([{
        "CONNOTE_RETURN_RT": key,
        "STATUS_POD_UPDATE": "Non RT",
        "IREG_CODE": "PS1",
        "ORIGIN": "SUB10000",
        "DEST": "CGK10000",
    }])


def test_merge_rt_uses_status_rt2_and_maps_selected_fields():
    rt = pd.DataFrame([{
        "AWB - Copy": "RT1", "ORIGIN": "SUB10000", "Status_RT": "wrong",
        "Status_RT2": "RT Final", "DEST_REV": "CCC", "CEK_MANIFEST": "Inbound",
        "Return Date Ongoing": pd.Timestamp("2023-02-01"), "CODING": "R01",
        "RECEIVED/REASON": "Done", "UNWANTED": "drop me",
    }])

    result = processor().merge_rt(merge_awb(), rt, posisi_source(), last_status_zona())

    assert result.loc[0, "Update Status by RT"] == "RT Final"
    assert result.loc[0, "Return Date"] == pd.Timestamp("2023-02-01")
    assert result.loc[0, "DEST RT"] == "CGK10000"
    assert result.loc[0, "RESPONCIBILITY"] == "Destination"
    assert result.loc[0, "GROUPING_OTS"] == "Open"
    assert "UNWANTED" not in result.columns


def test_merge_rt_uses_exact_key_and_empty_left_key_still_falls_back():
    rt = pd.DataFrame([{
        "AWB - Copy": "RT1", "ORIGIN": "SUB10000", "Status_RT2": "RT Final",
        "DEST_REV": "CCC", "CEK_MANIFEST": "Inbound", "Return Date Ongoing": pd.NaT,
        "CODING": "R01", "RECEIVED/REASON": "Done",
    }])
    exact_awb = pd.concat(
        [merge_awb(" RT1 "), merge_awb("RT1")], ignore_index=True
    )
    exact_result = processor().merge_rt(
        exact_awb, rt, posisi_source(), last_status_zona()
    )
    assert exact_result["Update Status by RT"].tolist() == ["Non RT", "RT Final"]

    empty_rt = rt.iloc[0:0]
    empty_result = processor().merge_rt(
        merge_awb(pd.NA), empty_rt, posisi_source(), last_status_zona()
    )
    assert empty_result.loc[0, "Update Status by RT"] == "Non RT"
    assert empty_result.loc[0, "GROUPING_OTS"] == "Closed"


def test_merge_rt_rejects_zero_coverage_for_nonempty_rt_keys():
    rt = pd.DataFrame([
        {"AWB - Copy": "OTHER", "Status_RT2": "RT Final"}
    ])

    with pytest.raises(ValueError, match=r"zero exact coverage.*RT1"):
        processor().merge_rt(
            merge_awb("RT1"), rt, posisi_source(), last_status_zona()
        )


def test_merge_rt_uses_non_rt_fallback_when_rt_dataset_is_empty(capsys):
    empty_rt = pd.DataFrame(columns=["AWB - Copy", "Status_RT2"])

    result = processor().merge_rt(
        merge_awb("RT1"), empty_rt, posisi_source(), last_status_zona()
    )

    assert len(result) == 1
    assert result.loc[0, "Update Status by RT"] == "Non RT"
    assert pd.isna(result.loc[0, "ORIGIN RT"])
    assert pd.isna(result.loc[0, "DEST RT"])
    assert pd.isna(result.loc[0, "CODING_RT"])
    assert "RT dataset has no valid keys" in capsys.readouterr().out


def test_merge_rt_allows_partial_exact_coverage(capsys):
    awb = pd.concat(
        [merge_awb("RT1"), merge_awb("MISSING")], ignore_index=True
    )
    rt = pd.DataFrame([
        {"AWB - Copy": "RT1", "Status_RT2": "RT Final"}
    ])

    result = processor().merge_rt(
        awb, rt, posisi_source(), last_status_zona()
    )

    assert result["Update Status by RT"].tolist() == ["RT Final", "Non RT"]
    output = capsys.readouterr().out
    assert "matched=1" in output
    assert "unmatched=1" in output


def test_merge_rt_does_not_match_null_or_empty_keys_and_preserves_order():
    awb = pd.concat(
        [merge_awb(pd.NA), merge_awb("RT1"), merge_awb(""), merge_awb("RT2")],
        ignore_index=True,
    )
    awb["ROW_ID"] = ["null", "rt1", "empty", "rt2"]
    rt = pd.DataFrame([
        {"AWB - Copy": pd.NA, "Status_RT2": "wrong-null"},
        {"AWB - Copy": "RT1", "Status_RT2": "RT Final"},
        {"AWB - Copy": "RT1", "Status_RT2": "RT Final"},
        {"AWB - Copy": "", "Status_RT2": "wrong-empty"},
        {"AWB - Copy": "RT2", "Status_RT2": "RT Final"},
    ])

    result = processor().merge_rt(awb, rt, posisi_source(), last_status_zona())

    assert result["ROW_ID"].tolist() == ["null", "rt1", "rt1", "empty", "rt2"]
    assert result["Update Status by RT"].tolist() == [
        "Non RT", "RT Final", "RT Final", "Non RT", "RT Final"
    ]


def test_merge_rt_rejects_projected_duplicate_explosion(monkeypatch):
    awb = pd.concat([merge_awb("RT1")] * 3, ignore_index=True)
    rt = pd.DataFrame([
        {"AWB - Copy": "RT1", "Status_RT2": "RT Final"},
        {"AWB - Copy": "RT1", "Status_RT2": "RT Final"},
    ])
    monkeypatch.setattr(TemplateProcessor, "MAX_RT_JOIN_ROWS", 5)
    monkeypatch.setattr(TemplateProcessor, "MAX_RT_JOIN_MULTIPLIER", 0)

    with pytest.raises(ValueError, match=r"projected.*6.*RT1"):
        processor().merge_rt(awb, rt, posisi_source(), last_status_zona())


def test_revise_status_pod_non_rt_forces_claim_status_for_c01_c02():
    source = pd.DataFrame({
        "Status_Update": ["Un Runsheet", "Un Runsheet", "Un Runsheet"],
        "ZONA": ["A", "C", "A"],
        "BIG_GROUPING_CUST": ["LAZADA", "LAZADA", "LAZADA"],
        "CODING": ["C01", "C02", "P01"],
    })

    result = processor().revise_status_pod_non_rt(source)

    assert result["STATUS_POD_UPDATE"].tolist() == [
        "Claim Missing",
        "Claim Damage",
        "Un Runsheet Ring 1",
    ]


def test_merge_rt_does_not_override_claim_coding_status():
    awb = merge_awb()
    awb["CODING"] = "C01"
    awb["STATUS_POD_UPDATE"] = "Un Runsheet Ring 1"
    rt = pd.DataFrame([{
        "AWB - Copy": "RT1", "ORIGIN": "SUB10000", "Status_RT2": "Rejection Return",
        "DEST_REV": "CCC", "CEK_MANIFEST": "Inbound",
        "Return Date Ongoing": pd.NaT, "CODING": "R25",
        "RECEIVED/REASON": "Done",
    }])
    posisi = pd.concat(
        [
            posisi_source(),
            pd.DataFrame({
                "Status": ["Claim Missing"],
                "Posisi after RT": ["Claim"],
                "Posisi after RT2": ["Destination"],
                "GROUPING_OTS": ["Closed"],
            }),
        ],
        ignore_index=True,
    )

    result = processor().merge_rt(awb, rt, posisi, last_status_zona())

    assert result.loc[0, "Update Status by RT"] == "Claim Missing"
    assert result.loc[0, "GROUPING_OTS"] == "Closed"


def test_add_final_columns_normalizes_date_to_midnight():
    source = pd.DataFrame({
        "GROUPING_OTS": ["Closed"],
        "BIG_GROUPING_CUST": ["OTHER"],
        "Update Status by RT": ["Success"],
        "CODING": ["P01"],
        "TGL_ENTRY": ["2026-06-02 15:31:00"],
    })

    result = processor().add_final_columns(source)

    assert result.loc[0, "DATE"] == pd.Timestamp("2026-06-02")
    assert result.loc[0, "PERIODE_OTS"] == "01-03"
    assert result.loc[0, "CLOSING_OTS"] == 26


def test_convert_power_query_numeric_columns_parses_excel_text_guards():
    source = pd.DataFrame({
        "QTY": ["'1.0", " 2 ", "", pd.NA],
        "GOODS_VALUE": ["'227900.0", "100", None, None],
        "CLOSING_OTS": ["6.0", 3, None, None],
        "WEIGHT": ["'0.5", "1.0", "", pd.NA],
        "STATUS_LATITUDE": ["-6.2", None, None, None],
        "STATUS_LONGITUDE": ["106.8", None, None, None],
    })

    result = processor().convert_power_query_numeric_columns(source)

    assert result["QTY"].tolist()[:2] == [1, 2]
    assert result["GOODS_VALUE"].tolist()[:2] == [227900, 100]
    assert result["CLOSING_OTS"].tolist()[:2] == [6, 3]
    assert result["WEIGHT"].tolist()[:2] == [0.5, 1.0]
    assert str(result["QTY"].dtype) == "Int64"
    assert str(result["WEIGHT"].dtype) == "Float64"
    assert result["QTY"].iloc[2:].isna().all()


def test_excel_writer_writes_converted_numeric_values_as_numeric_cells(tmp_path):
    subject = processor()
    typed = subject.convert_power_query_numeric_columns(pd.DataFrame({
        "QTY": ["'1.0"],
        "WEIGHT": ["0.5"],
    }))
    path = tmp_path / "numeric.xlsx"

    subject._save_dataframe(typed, str(path))

    workbook = load_workbook(path, read_only=True, data_only=True)
    row = list(workbook.active.iter_rows(min_row=2, max_row=2))[0]
    assert row[0].data_type == "n"
    assert row[0].value == 1
    assert row[1].data_type == "n"
    assert row[1].value == 0.5
    workbook.close()


def test_convert_power_query_numeric_columns_rejects_nonnumeric_value():
    with pytest.raises(ValueError, match=r"QTY.*not-a-number"):
        processor().convert_power_query_numeric_columns(
            pd.DataFrame({"QTY": ["not-a-number"]})
        )


def test_convert_power_query_integer_columns_round_half_to_even():
    source = pd.DataFrame({
        "BILNOTE_AMOUNT": ["145795.7", "2.5", "3.5", "-1.5", pd.NA],
        "WEIGHT": ["1.75", "2.5", "3.5", "-1.5", pd.NA],
    })

    result = processor().convert_power_query_numeric_columns(source)

    assert result["BILNOTE_AMOUNT"].tolist()[:4] == [145796, 2, 4, -2]
    assert result["BILNOTE_AMOUNT"].isna().iloc[4]
    assert result["WEIGHT"].tolist()[:4] == [1.75, 2.5, 3.5, -1.5]
    assert str(result["BILNOTE_AMOUNT"].dtype) == "Int64"
    assert str(result["WEIGHT"].dtype) == "Float64"


def test_process_applies_numeric_contract_before_output(monkeypatch):
    subject = TemplateProcessor(
        pd.DataFrame({"QTY": ["'1.0"], "WEIGHT": ["0.5"]}),
        pd.DataFrame(),
        "unused.xlsx",
    )
    empty_references = tuple(pd.DataFrame() for _ in range(6))
    monkeypatch.setattr(
        subject, "load_references", lambda: empty_references
    )
    for method_name in (
        "process_awb",
        "revise_status_pod_non_rt",
        "merge_rt",
        "add_final_columns",
        "add_aging_carrer",
        "reorder_columns",
        "_convert_date_columns",
    ):
        monkeypatch.setattr(
            subject,
            method_name,
            lambda frame, *args: frame,
        )

    saved = {}
    monkeypatch.setattr(
        subject,
        "_save_output",
        lambda frame: saved.setdefault("frame", frame.copy()),
    )

    result = subject.process()

    assert result.loc[0, "QTY"] == 1
    assert result.loc[0, "WEIGHT"] == 0.5
    assert str(result["QTY"].dtype) == "Int64"
    assert str(saved["frame"]["WEIGHT"].dtype) == "Float64"


def test_process_treats_none_rt_input_as_empty_dataframe(monkeypatch):
    subject = TemplateProcessor(
        pd.DataFrame({"QTY": ["1"]}),
        None,
        "unused.xlsx",
    )
    monkeypatch.setattr(
        subject,
        "load_references",
        lambda: tuple(pd.DataFrame() for _ in range(6)),
    )
    for method_name in (
        "process_awb",
        "revise_status_pod_non_rt",
        "add_final_columns",
        "add_aging_carrer",
        "reorder_columns",
        "_convert_date_columns",
    ):
        monkeypatch.setattr(
            subject,
            method_name,
            lambda frame, *args: frame,
        )

    captured = {}

    def capture_rt(frame, rt, *args):
        captured["rt"] = rt.copy()
        return frame

    monkeypatch.setattr(subject, "merge_rt", capture_rt)
    monkeypatch.setattr(subject, "_save_output", lambda frame: None)

    result = subject.process()

    assert captured["rt"].empty
    assert result.loc[0, "QTY"] == 1


def recorded_power_query_columns():
    query = (
        Path(__file__).parents[1]
        / "data" / "pq_codes" / "process_template" / "main.txt"
    ).read_text(encoding="utf-8")
    reorder_line = next(
        line for line in query.splitlines()
        if 'Table.ReorderColumns' in line
    )
    return re.findall(r'"([^"]+)"', reorder_line)[1:]


def test_reorder_columns_enforces_exact_power_query_schema():
    wanted = recorded_power_query_columns()
    source = pd.DataFrame([{column: pd.NA for column in wanted}])
    source["Update Status by RT"] = "Success"
    source["STATUS_POD_UPDATE"] = "temporary"
    source["LAST_OFFICE_DATE"] = "extra"
    source["SOURCE_FILE"] = "extra"

    result = processor().reorder_columns(source)

    assert len(wanted) == 217
    assert result.columns.tolist() == wanted
    assert result.loc[0, "STATUS_POD_UPDATE"] == "Success"


def test_reorder_columns_rejects_missing_required_power_query_column():
    wanted = recorded_power_query_columns()
    source = pd.DataFrame([{column: pd.NA for column in wanted if column != "AWB"}])
    source["Update Status by RT"] = "Success"

    with pytest.raises(ValueError, match=r"missing required.*AWB"):
        processor().reorder_columns(source)
