import numpy as np
import pandas as pd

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


def test_merge_rt_uses_exact_key_and_empty_rt_still_falls_back():
    rt = pd.DataFrame([{
        "AWB - Copy": "RT1", "ORIGIN": "SUB10000", "Status_RT2": "RT Final",
        "DEST_REV": "CCC", "CEK_MANIFEST": "Inbound", "Return Date Ongoing": pd.NaT,
        "CODING": "R01", "RECEIVED/REASON": "Done",
    }])
    exact_result = processor().merge_rt(
        merge_awb(" RT1 "), rt, posisi_source(), last_status_zona()
    )
    assert exact_result.loc[0, "Update Status by RT"] == "Non RT"

    empty_rt = rt.iloc[0:0]
    empty_result = processor().merge_rt(
        merge_awb(), empty_rt, posisi_source(), last_status_zona()
    )
    assert empty_result.loc[0, "Update Status by RT"] == "Non RT"
    assert empty_result.loc[0, "GROUPING_OTS"] == "Closed"


def test_reorder_columns_applies_power_query_cleanup_without_synthesizing():
    source = pd.DataFrame({
        "EXTRA": [1, 2],
        "AWB": ["A", "A"],
        "STATUS_POD_UPDATE": ["temporary", "temporary"],
        "Update Status by RT": ["RT Final", "Non RT"],
        "Posisi 3": ["Origin", "Origin"],
        "RESPONCIBILITY": ["Destination", "Origin"],
        "Status RT": ["RT Final", np.nan],
        "GROUPING_OTS": ["Open", "Closed"],
    })

    result = processor().reorder_columns(source)

    assert result.columns.tolist() == ["AWB", "RESPONCIBILITY", "STATUS_POD_UPDATE", "EXTRA"]
    assert result["STATUS_POD_UPDATE"].tolist() == ["RT Final", "Non RT"]
    assert result["AWB"].tolist() == ["A", "A"]
