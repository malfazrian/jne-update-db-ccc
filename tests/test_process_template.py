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
        "CUST_INDUSTRY_NEW": ["Bank"], "BIG_GROUPING_CUST": ["BANK BCA"],
        "PIC_NAME_NEW RELATION": ["PIC"], "PIC SUPPORT DATA": ["Support"],
        "CATEGORY": ["Cat"], "REFERENCE CUST CCC": ["Ref"],
    })
    users = pd.DataFrame({"USER ID": ["USER1"], "UNIT": ["CCC"], "DEPT": ["OPS"]})
    pod = pd.DataFrame({"CODE": ["C1", " C1 "], "CATEGORY": ["wrong", "right"]})

    result = processor().process_awb(awb_source(), zona, undel, shipper, users, pod)

    assert result["REASON RETURN"].tolist() == ["first", "second"]
    assert result["STATUS_VERSI_CCC"].tolist() == ["right", "right"]
    assert result["CUST_INDUSTRY"].tolist() == ["Bank", "Bank"]
    assert result["PERIODE_WEEK"].tolist() == ["WEEK 1", "WEEK 1"]
