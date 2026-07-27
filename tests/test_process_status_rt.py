import numpy as np
import pandas as pd

from process_status_rt import RTStatusProcessor


def processor():
    return RTStatusProcessor("", "", "", "")


def test_load_rt_files_skips_csv_without_required_awb_column(tmp_path, capsys):
    (tmp_path / "valid.csv").write_text("AWB,ORIGIN\n'RT1,CGK\n", encoding="utf-8")
    (tmp_path / "request_list.csv").write_text(
        "CONNOTE_RETURN_RT\nRT1\n", encoding="utf-8"
    )
    subject = RTStatusProcessor(str(tmp_path), "", "", "")

    result = subject.load_rt_files()

    assert result["AWB"].tolist() == ["'RT1"]
    assert "request_list.csv" in capsys.readouterr().out


def test_initial_transform_masks_contacts_and_keeps_plain_awb_key():
    source = pd.DataFrame(
        {
            "AWB": ["prefix'123", "123"],
            "CONTACT": ["Alice", "Bob"],
            "NOTELP": ["1", "2"],
        }
    )

    result = processor().initial_transforms(source)

    assert result.loc[0, "AWB - Copy"] == "123"
    assert result.loc[1, "AWB - Copy"] == "123"
    assert result["CONTACT"].tolist() == ["*****", "*****"]
    assert result["NOTELP"].tolist() == ["*****", "*****"]


def test_initial_transform_builds_canonical_rt_key_from_delimited_and_plain_awb():
    source = pd.DataFrame(
        {
            "AWB": ["prefix'RT1", "'RT2", " RT3 ", pd.NA, ""],
            "CONTACT": ["1"] * 5,
            "NOTELP": ["2"] * 5,
        }
    )

    result = processor().initial_transforms(source)

    assert result["AWB - Copy"].iloc[:3].tolist() == ["RT1", "RT2", "RT3"]
    assert result["AWB - Copy"].iloc[3:].isna().all()


def test_irregularity_lookup_does_not_trim_join_keys():
    source = pd.DataFrame(
        {
            "CODING_STATUS_FW": [np.nan],
            "CODING": ["OK"],
            "IREG_CODE": [" X01 "],
            "CEK_MANIFEST": ["Un Manifest"],
            "Status Receiving": ["Receiving"],
            "AWB_CANCEL": [np.nan],
            "DATE_RUNSHEET": [pd.NaT],
            "RUNSHEET_NO": [np.nan],
            "TGL_TARIK_REPORT": [pd.Timestamp("2026-07-23")],
            "CONFIRM_SHIPMENT_UNDEL": [np.nan],
        }
    )
    status_pod = pd.DataFrame(
        {
            "POD_CODE": ["OK", "X01"],
            "Status POD Update": ["Open POD", "Damage"],
        }
    )

    result = processor().add_block2_columns(source, status_pod)

    assert pd.isna(result.loc[0, "Status Irregularity"])
    assert result.loc[0, "Status_Update"] == "Open POD"


def block3_source(**overrides):
    values = {
        "Status_Update": "Open POD",
        "CODING": "OK",
        "RUNSHEET_COURIER_NAME": np.nan,
        "NOREF": np.nan,
        "DEST": "CCC",
        "HVO_HUB_DESTINATION_NAME": np.nan,
        "HVO_HUB_NAME": "BANMAS HUB",
        "PRA_RUNSHEET_NAME": np.nan,
        "PRA_RUNSHEET_DATE": pd.NaT,
        "HVI_NO": np.nan,
        "HVI_DATE": pd.NaT,
    }
    values.update(overrides)
    return pd.DataFrame([values])


def posisi_source():
    return pd.DataFrame({"Status": ["Open POD"], "Status_RT": ["Open POD"]})


def hub_source():
    return pd.DataFrame(
        {
            "HVO_DESTINATION_NAME": ["BANMAS HUB"],
            "AREA_2": ["Return Bandara Mas"],
            "3LC": ["CCC"],
        }
    )


def test_on_forward_banmas_label_uses_hvo_area():
    result = processor().add_block3_columns(
        block3_source(), posisi_source(), hub_source()
    )

    assert result.loc[0, "DEST_REV"] == "CCC"
    assert result.loc[0, "Cek Inbound Banmas"] == "On Forward from Return Bandara Mas"


def test_pra_runsheet_courier_takes_precedence_over_hvi_for_banmas_details():
    courier = "DEDI AFRIYANTO"
    pra_date = pd.Timestamp("2026-07-20")
    hvi_date = pd.Timestamp("2026-07-21")
    result = processor().add_block3_columns(
        block3_source(
            PRA_RUNSHEET_NAME=courier,
            PRA_RUNSHEET_DATE=pra_date,
            HVI_NO="CGK123",
            HVI_DATE=hvi_date,
            HVO_HUB_DESTINATION_NAME="BANMAS HUB",
        ),
        posisi_source(),
        hub_source(),
    )

    assert result.loc[0, "Date Inbound Banmas"] == pra_date
    assert result.loc[0, "User Inbound Banmas"] == courier


def block4_source(**overrides):
    values = {
        "PICKUP_STATUS": np.nan,
        "PICKUP_DATE": pd.NaT,
        "TGL_ENTRY": pd.Timestamp("2026-07-01"),
        "ORIGIN": "CGK",
        "DEST": "CGK",
        "HBG_DATE": pd.NaT,
        "OUTBOUND_MANIFEST_DATE": pd.NaT,
        "1ST_HVO_DATE": pd.Timestamp("2026-07-20"),
        "INBOUND_MANIFEST_DATE": pd.NaT,
        "PRA_RUNSHEET_DATE": pd.NaT,
        "MANIFEST_TRANSIT_SUBAGEN_DATE": pd.NaT,
        "MANIFEST_INBOUND_SUBAGEN_DATE": pd.NaT,
        "TGL_RECEIVED": pd.NaT,
        "TGL_UPDATE_STATUS_POD": pd.NaT,
        "Status_RT2": "Open POD",
        "CONNOTE_RETURN_RT": np.nan,
        "DATE_CONNOTE_RETURN_RT": pd.NaT,
        "TGL_TARIK_REPORT": pd.Timestamp("2026-07-23"),
        "CODING": "OK",
    }
    values.update(overrides)
    return pd.DataFrame([values])


def test_om_hvo_hbg_uses_first_hvo_for_same_origin_destination():
    result = processor().add_block4_columns(block4_source())
    assert result.loc[0, "OM/HVO/HBG Date RT"] == pd.Timestamp("2026-07-20")


def test_hbg_date_takes_precedence_over_om_hvo():
    hbg_date = pd.Timestamp("2026-07-21")
    result = processor().add_block4_columns(block4_source(HBG_DATE=hbg_date))
    assert result.loc[0, "OM/HVO/HBG Date RT"] == hbg_date


def test_clean_columns_reorders_without_dropping_unlisted_source_columns():
    source = pd.DataFrame(
        columns=[
            "PROJECT_KR",
            "AWB",
            "AWB - Copy",
            "ID_ACCOUNT",
            "SHIPPER_NAME",
            "Date R25",
            "Date R24",
        ]
    )

    result = processor().clean_columns(source)

    assert result.columns[:4].tolist() == [
        "AWB",
        "AWB - Copy",
        "ID_ACCOUNT",
        "SHIPPER_NAME",
    ]
    assert "PROJECT_KR" in result.columns
    assert result.columns[-2:].tolist() == ["Date R25", "Date R24"]
    assert result.columns.tolist() == [
        "AWB",
        "AWB - Copy",
        "ID_ACCOUNT",
        "SHIPPER_NAME",
        "PROJECT_KR",
        "Date R25",
        "Date R24",
    ]
