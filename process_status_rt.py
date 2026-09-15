import pandas as pd
import numpy as np
import os
import glob
from typing import Optional
from parse_dates import normalize_all_dates

class RTStatusProcessor:
    def __init__(self, rt_folder: str, status_pod_file: str, posisi_file: str, hub_file: str):
        """
        Initialize with paths to RT folder and reference files.
        """
        self.rt_folder = rt_folder
        self.status_pod_file = status_pod_file
        self.posisi_file = posisi_file
        self.hub_file = hub_file

    def load_rt_files(self) -> pd.DataFrame:
        """Load and concatenate all RT CSV files."""
        files = glob.glob(os.path.join(self.rt_folder, "*.csv"))

        df_list = []

        for file in files:

            try:
                temp = pd.read_csv(file, encoding="utf-8-sig", low_memory=False)
            except UnicodeDecodeError:
                temp = pd.read_csv(file, encoding="cp1252", low_memory=False)

            # bersihkan header dari BOM/spasi
            temp.columns = (
                temp.columns
                .str.replace('\ufeff', '', regex=False)
                .str.strip()
            )

            missing_columns = {"AWB"} - set(temp.columns)
            if missing_columns:
                missing_text = ", ".join(sorted(missing_columns))
                print(
                    f"Skipping invalid RT CSV '{os.path.basename(file)}': "
                    f"missing required columns: {missing_text}"
                )
                continue

            df_list.append(temp)

        if not df_list:
            print("No RT files found in the specified folder.")
            return pd.DataFrame()  # Return empty DataFrame if no files found
        
        df = pd.concat(df_list, ignore_index=True)

        return df

    def load_references(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Load reference Excel files."""
        status_pod = pd.read_excel(self.status_pod_file)
        posisi = pd.read_excel(self.posisi_file, sheet_name="posisisis")
        hub_cgk = pd.read_excel(self.hub_file)

        # Clean column names
        status_pod.columns = status_pod.columns.str.strip()
        posisi.columns = posisi.columns.str.strip()
        hub_cgk.columns = hub_cgk.columns.str.strip()

        return status_pod, posisi, hub_cgk

    def initial_transforms(self, df: pd.DataFrame) -> pd.DataFrame:
        """Perform initial transformations."""
        df = df.copy()
        df = df.replace("", np.nan)
        awb = df["AWB"].astype("string").str.strip()
        has_delimiter = awb.str.contains("'", regex=False, na=False)
        delimited_key = awb.str.split("'", n=1).str[1]
        df["AWB - Copy"] = (
            delimited_key.where(has_delimiter, awb)
            .str.strip()
            .replace("", pd.NA)
        )
        df['CONTACT'] = '*****'
        df['NOTELP'] = '*****'
        return df

    def add_status_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Add Jenis Pengiriman, Status Receiving, Outbound, Inbound, CEK_MANIFEST."""
        df = df.copy()

        df["Jenis Pengiriman"] = "Domestik"
        df.loc[df["DEST"].astype(str).str[:3] == df["ORIGIN"].astype(str).str[:3], "Jenis Pengiriman"] = "Intracity"
        df.loc[df["ORIGIN"].isna() | df["DEST"].isna(), "Jenis Pengiriman"] = np.nan

        def status_receiving(row):
            if pd.isna(row["TGL_ENTRY"]):
                return "Invalid AWB"
            if pd.notna(row["RECEIVING"]):
                return "Receiving"
            if pd.isna(row["RECEIVING"]) and pd.notna(row["HBAG_NO"]):
                return "Hbag"
            if pd.isna(row["RECEIVING"]) and row["CODING"] == "CL1":
                return "Auto Closed Origin (CL1)"
            if pd.isna(row["RECEIVING"]):
                return "Un Receiving"
            return None

        df["Status Receiving"] = df.apply(status_receiving, axis=1)

        def status_outbound(row):
            if pd.notna(row["IREG_MANIFEST"]):
                return "Outbound X-Ray"
            if pd.notna(row["OUTBOUND_MANIFEST"]):
                return "Outbound"
            if pd.notna(row["HVO_NO"]) and row["Jenis Pengiriman"] == "Intracity":
                return "HVO"
            return "Un Manifest"

        df["Status Outbound"] = df.apply(status_outbound, axis=1)

        def status_inbound(row):
            if pd.notna(row["INBOUND_MANIFEST"]):
                return "Inbound"
            if pd.notna(row["PRA_RUNSHEET_NO"]):
                return "Pra-Runsheet"
            if pd.notna(row["MANIFEST_INBOUND_SUBAGEN_NO"]):
                return "Inbound MTI"
            if pd.notna(row["MANIFEST_TRANSIT_SUBAGEN_NO"]):
                return "Inbound MTS"
            if pd.notna(row["NO_CNOTE_FW"]):
                return "Inbound FW"
            if str(row["HVI_NO"])[:3] == str(row["DEST"])[:3]:
                return "HVI"
            return "Un Inbound"

        df["Status Inbound"] = df.apply(status_inbound, axis=1)

        def cek_manifest(row):
            if row["Status Inbound"] != "Un Inbound":
                return "Inbound"
            if row["Status Inbound"] == "Un Inbound" and row["Status Outbound"] != "Un Manifest":
                return "On Forward Destination"
            if row["Status Inbound"] == "Un Inbound" and row["Status Outbound"] == "Un Manifest" and row["Status Receiving"] == "Receiving":
                return "Un Manifest"
            if row["Status Inbound"] == "Un Inbound" and row["Status Outbound"] == "Un Manifest" and row["Status Receiving"] == "Hbag":
                return "Un Receiving"
            return row["Status Receiving"]

        df["CEK_MANIFEST"] = df.apply(cek_manifest, axis=1)
        
        return df

    def add_block2_columns(self, df: pd.DataFrame, status_pod: pd.DataFrame) -> pd.DataFrame:
        """Add NEWCODING, merges, and revisions."""
        df = df.copy()

        df["NEWCODING"] = np.where(
            df["CODING_STATUS_FW"].notna(),
            df["CODING_STATUS_FW"],
            df["CODING"]
        )

        # VLOOKUP STATUS POD
        status_lookup = status_pod[["POD_CODE", "Status POD Update"]]
        df = df.merge(status_lookup, left_on="NEWCODING", right_on="POD_CODE", how="left")
        df.rename(columns={"Status POD Update": "Status POD Update"}, inplace=True)

        # VLOOKUP IRREGULARITY
        irreg_lookup = status_pod[["POD_CODE", "Status POD Update"]].rename(
            columns={"Status POD Update": "Status Irregularity"}
        )

        df = df.merge(irreg_lookup, left_on="IREG_CODE", right_on="POD_CODE", how="left")
        df.drop(columns=["POD_CODE_x", "POD_CODE_y"], inplace=True)

        # REVISI CL1
        def revisi_cl1(row):
            if row["Status POD Update"] != "Auto Closed Origin (CL1)":
                return row["Status POD Update"]
            if row["CEK_MANIFEST"] == "Inbound":
                return "Open POD"
            if row["CEK_MANIFEST"] == "On Forward Destination":
                return "On Forward Destination"
            if row["CEK_MANIFEST"] == "Auto Closed Origin (CL1)":
                return "Auto Closed Origin (CL1)"
            return "Auto Closed Origin (CL1)"

        df["Revisi CL1"] = df.apply(revisi_cl1, axis=1)

        # REVISI INVALID AWB
        df["Revisi Invalid"] = np.where(
            df["Status Receiving"] == "Invalid AWB",
            "Invalid AWB",
            df["Revisi CL1"]
        )

        # REVISI STATUS ORIGIN
        def revisi_origin(row):
            if (pd.isna(row["Revisi Invalid"]) or row["Revisi Invalid"] == "Auto Closed Origin (CL1)") and row["AWB_CANCEL"] == "Y":
                return "AWB Cancel"
            if (pd.isna(row["Revisi Invalid"]) or row["Revisi Invalid"] == "Auto Closed Origin (CL1)") and pd.isna(row["AWB_CANCEL"]) and row["NEWCODING"] == "CL1":
                return "Auto Closed Origin (CL1)"
            if (pd.isna(row["Revisi Invalid"]) or row["Revisi Invalid"] == "Auto Closed Origin (CL1)") and pd.isna(row["AWB_CANCEL"]) and row["NEWCODING"] != "CL1" and row["CEK_MANIFEST"] != "Inbound" and row["Status Irregularity"] == "Tidak Lolos X-Ray":
                return "Problem X-Ray"
            if (pd.isna(row["Revisi Invalid"]) or row["Revisi Invalid"] == "Auto Closed Origin (CL1)") and pd.isna(row["AWB_CANCEL"]) and row["NEWCODING"] != "CL1" and row["CEK_MANIFEST"] != "Inbound":
                return row["CEK_MANIFEST"]
            return row["Revisi Invalid"]

        df["Revisi Status Origin"] = df.apply(revisi_origin, axis=1)

        # REVISI STATUS OPEN POD
        def revisi_open_pod(row):
            if pd.isna(row["Revisi Status Origin"]) and pd.isna(row["DATE_RUNSHEET"]):
                return "Un Runsheet"
            if pd.isna(row["Revisi Status Origin"]) and pd.notna(row["RUNSHEET_NO"]):
                if pd.to_datetime(row["DATE_RUNSHEET"]).date() >= pd.to_datetime(row["TGL_TARIK_REPORT"]).date():
                    return "On Delivery"
                else:
                    return "Open POD"
            return row["Revisi Status Origin"]

        df["Revisi Status Open POD"] = df.apply(revisi_open_pod, axis=1)

        # REVISI UNDEL
        def revisi_undel(row):
            if row["Revisi Status Open POD"] == "Undel":
                if pd.isna(row["DATE_RUNSHEET"]):
                    return "Undel"
                if pd.to_datetime(row["DATE_RUNSHEET"]).date() <= pd.to_datetime(row["TGL_TARIK_REPORT"]).date():
                    return "Undel"
                if pd.to_datetime(row["DATE_RUNSHEET"]).date() > pd.to_datetime(row["TGL_TARIK_REPORT"]).date():
                    return "On Delivery"
            return row["Revisi Status Open POD"]

        df["Revisi Undel"] = df.apply(revisi_undel, axis=1)

        # REVISI HOLD WH
        def revisi_hold(row):
            if row["Revisi Undel"] == "Undel":
                if pd.isna(row["CONFIRM_SHIPMENT_UNDEL"]):
                    return "Undel"
                if "WH" in str(row["CONFIRM_SHIPMENT_UNDEL"]):
                    return "Hold WH Destination"
            return row["Revisi Undel"]

        df["Revisi Hold WH"] = df.apply(revisi_hold, axis=1)

        # REVISI IRREGULARITY
        def revisi_irreg(row):
            if row["Status Irregularity"] in ["Damage", "Missing"] and row["CEK_MANIFEST"] != "Inbound":
                if row["Revisi Hold WH"] not in ["Rejection Return", "Return Shipper", "Return_Destroyed"]:
                    return "Return_" + str(row["Status Irregularity"])
            return row["Revisi Hold WH"]

        df["Status_Update"] = df.apply(revisi_irreg, axis=1)
        return df

    def add_block3_columns(self, df: pd.DataFrame, posisi: pd.DataFrame, hub_cgk: pd.DataFrame) -> pd.DataFrame:
        """Add Status_RT, Status_RT2, JNAT/JNXB, HUB lookups."""
        df = df.copy()

        # VLOOKUP STATUS RT
        posisi_lookup = posisi[["Status", "Status_RT"]]
        df = df.merge(posisi_lookup, left_on="Status_Update", right_on="Status", how="left")
        df.drop(columns=["Status"], inplace=True)

        # STATUS RT2
        banmas_courier = [
            "DEDI AFRIYANTO", "PUTRA APRIYANDI", "HENDRO SUMANTO", "EDY SAPUTRA",
            "KHOIRUL ANWAR", "ANGGER FAJAR WIWOHO"
        ]
        df["Status_RT2"] = np.where(
            (df["CODING"] == "CR7") & (df["RUNSHEET_COURIER_NAME"].isin(banmas_courier)),
            "WH CCC",
            df["Status_RT"]
        )

        # JNAT / JNXB
        df["JNAT/JNXB"] = np.where(
            (
                (df["NOREF"].astype(str).str.contains("JNAT")) &
                (df["DEST"].astype(str).str[:3].isin(["CGK", "TGR"]))
            ) |
            (
                (df["NOREF"].astype(str).str.contains("JNXB")) &
                (df["DEST"].astype(str).str[:3].isin(["CGK", "TGR"]))
            ),
            "CCC",
            None
        )

        # LOOKUP HUB HVI
        df["HVO_HUB_DESTINATION_NAME"] = df["HVO_HUB_DESTINATION_NAME"].astype(object)
        hub_cgk["HVO_DESTINATION_NAME"] = hub_cgk["HVO_DESTINATION_NAME"].astype(object)
        df = df.merge(
            hub_cgk[["HVO_DESTINATION_NAME", "AREA_2", "3LC"]],
            left_on="HVO_HUB_DESTINATION_NAME",
            right_on="HVO_DESTINATION_NAME",
            how="left"
        )
        df.rename(columns={"AREA_2": "AREA_HVI", "3LC": "3LC_HVI"}, inplace=True)
        df.drop(columns=["HVO_DESTINATION_NAME"], inplace=True)

        # LOOKUP HUB HVO
        df["HVO_HUB_NAME"] = df["HVO_HUB_NAME"].astype(object)
        df = df.merge(
            hub_cgk[["HVO_DESTINATION_NAME", "AREA_2", "3LC"]],
            left_on="HVO_HUB_NAME",
            right_on="HVO_DESTINATION_NAME",
            how="left"
        )
        df.rename(columns={"AREA_2": "AREA_HVO", "3LC": "3LC_HVO"}, inplace=True)
        df.drop(columns=["HVO_DESTINATION_NAME"], inplace=True)

        pra_banmas = df["PRA_RUNSHEET_NAME"].isin(banmas_courier)
        hvi_banmas = (
            (df["HVI_NO"].astype(str).str[:3] == "CGK") &
            (df["AREA_HVI"] == "Return Bandara Mas")
        )

        # Cek Inbound Banmas
        df["Cek Inbound Banmas"] = None
        df.loc[
            pra_banmas | hvi_banmas,
            "Cek Inbound Banmas"
        ] = "Inbound Banmas"

        # Date Inbound Banmas
        df["Date Inbound Banmas"] = None
        df.loc[pra_banmas, "Date Inbound Banmas"] = df["PRA_RUNSHEET_DATE"]
        df.loc[
            ~pra_banmas & hvi_banmas,
            "Date Inbound Banmas"
        ] = df["HVI_DATE"]

        # User Inbound Banmas
        df["User Inbound Banmas"] = None
        df.loc[pra_banmas, "User Inbound Banmas"] = df["PRA_RUNSHEET_NAME"]
        df.loc[
            ~pra_banmas & hvi_banmas,
            "User Inbound Banmas"
        ] = "HVI Return Banmas"

        # DEST_REV
        df["DEST_REV"] = df["DEST"]
        df.loc[df["Cek Inbound Banmas"] == "Inbound Banmas", "DEST_REV"] = "CCC"
        df.loc[df["Cek Inbound Banmas"].isna() & df["3LC_HVI"].notna(), "DEST_REV"] = df["3LC_HVI"]

        on_forward = (df["DEST_REV"] == "CCC") & df["Cek Inbound Banmas"].isna()
        df.loc[on_forward, "Cek Inbound Banmas"] = (
            "On Forward from " + df.loc[on_forward, "AREA_HVO"].fillna("")
        ).str.rstrip()

        return df

    def add_block4_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Add date and other final columns."""
        df = df.copy()

        # FIX ENTRY
        df["Fix_Entry"] = np.where(
            df["PICKUP_STATUS"] == "S01",
            df["PICKUP_DATE"],
            df["TGL_ENTRY"]
        )

        # 3LC ORIGIN
        df["3LC_ORG"] = df["ORIGIN"].astype(str).str[:3]

        # ORG_DEST
        df["ORG_DEST"] = df["3LC_ORG"] == df["DEST"].astype(str).str[:3]

        # OM/HVO/HBG DATE RT
        df["OM_HVO"] = np.where(
            df["OUTBOUND_MANIFEST_DATE"].isna() & df["ORG_DEST"],
            df["1ST_HVO_DATE"],
            df["OUTBOUND_MANIFEST_DATE"]
        )
        df["OM/HVO/HBG Date RT"] = np.where(
            df["HBG_DATE"].isna(),
            df["OM_HVO"],
            df["HBG_DATE"]
        )

        # IM/HVI DATE RT
        df["IM/HVI Date RT"] = np.where(
            df["INBOUND_MANIFEST_DATE"].isna(),
            pd.NaT,
            df["INBOUND_MANIFEST_DATE"]
        )

        # IM/HVI/PRA DATE RT
        df["IM/HVI/PRA Date RT"] = np.where(
            df["IM/HVI Date RT"].isna(),
            df["PRA_RUNSHEET_DATE"],
            df["IM/HVI Date RT"]
        )

        # MTS DATE RT
        df["MTS Date RT"] = df["MANIFEST_TRANSIT_SUBAGEN_DATE"]

        # MTI DATE RT
        df["MTI Date RT"] = df["MANIFEST_INBOUND_SUBAGEN_DATE"]

        # POD DATE
        df["POD Date"] = np.where(
            df["TGL_RECEIVED"].isna(),
            df["TGL_UPDATE_STATUS_POD"],
            df["TGL_RECEIVED"]
        )

        # RETURN DATE
        df["Return Date"] = np.where(
            (df["POD Date"].notna()) & (df["Status_RT2"] == "Return Shipper"),
            df["POD Date"],
            pd.NaT
        )

        # RETURN DATE 2
        df["Return Date 2"] = np.where(
            df["Return Date"].isna() & df["CONNOTE_RETURN_RT"].notna(),
            df["DATE_CONNOTE_RETURN_RT"],
            pd.NaT
        )

        # CONSIDERED CLOSED
        df["Considered Closed"] = np.where(
            df["Status_RT2"].isin([
                "Rejection Return", "Return_Damage", "Return_Destroyed", "Return_Missing"
            ]),
            "Considered Closed",
            None
        )

        # RETURN DATE 3
        df["Return Date 3"] = np.where(
            df["Return Date 2"].notna(),
            df["Return Date 2"],
            np.where(
                (df["Return Date 2"].isna()) & (df["Considered Closed"] == "Considered Closed"),
                df["POD Date"],
                pd.NaT
            )
        )

        # RETURN DATE ONGOING
        df["Return Date Ongoing"] = np.where(
            df["Return Date 3"].notna(),
            df["Return Date 3"],
            df["TGL_TARIK_REPORT"]
        )

        # DATE R25
        df["Date R25"] = np.where(
            df["CODING"] == "R25",
            df["TGL_RECEIVED"],
            pd.NaT
        )

        # DATE R24
        df["Date R24"] = np.where(
            df["CODING"] == "R24",
            df["TGL_RECEIVED"],
            pd.NaT
        )

        return df

    def clean_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Remove query helpers and apply Power Query-style column ordering."""
        df = df.drop(
            columns=[
                "NEWCODING", "Status POD Update", "Status Irregularity",
                "Revisi CL1", "Revisi Invalid", "Revisi Status Origin",
                "Revisi Status Open POD", "Revisi Undel", "Revisi Hold WH",
                "JNAT/JNXB", "AREA_HVI", "3LC_HVI", "AREA_HVO", "3LC_HVO",
                "3LC_ORG", "ORG_DEST", "OM_HVO", "POD Date", "IM/HVI Date RT",
            ],
            errors="ignore",
        )
        ordered_columns = [
            "AWB", "AWB - Copy", "ID_ACCOUNT", "SHIPPER_NAME", "TGL_ENTRY", "CONSIGNEE_NAME", "ADDR1", "ADDR2", "LAST_OFFICE_DATE", "LAST_WAREHOUSE_DATE", "ADDR3", "CONTACT", "NOTELP", "NOREF", "ORIGIN", "DEST", "SERVICE", "QTY", "WEIGHT", "GOODS_DESCR", "INSURANCE_ID", "GOODS_VALUE", "INSURANCE_VALUE(+)", "AMOUNT", "INTRUCTION", "NOTICE", "HOLD_REASON", "RECEIVING", "RECEIVING_DATE", "OUTBOUND_MANIFEST", "OUTBOUND_MANIFEST_DATE", "INBOUND_MANIFEST", "USER_IM", "INBOUND_MANIFEST_DATE", "MANIFEST_TRANSIT_AGEN", "DATE_TRANSIT", "HVO_NO", "HVO_DATE", "HVO_HUB", "HVO_HUB_NAME", "HVO_HUB_DESTINATION", "HVO_HUB_DESTINATION_NAME", "HVI_NO", "HVI_DATE", "RUNSHEET_NO", "DATE_RUNSHEET", "RUNSHEET_COURIER_ID", "RUNSHEET_COURIER_NAME", "CODING", "STATUS_POD", "Status_Update", "TGL_RECEIVED", "STATUS_LATITUDE", "STATUS_LONGITUDE", "AGING", "ETD", "SLA", "CARRER", "RECEIVED/REASON", "TGL_UPDATE_STATUS_POD", "WUS_OUTGOING_CODE", "WUS_REMARKS", "WUS_DATE", "INVOICED", "AWB_CANCEL", "COD_FLAG", "BILNOTE_FLAG", "BILNOTE_AMOUNT", "REFNO_UOB", "SCO_NO", "WO/DO/PO", "NO_INVOICE", "PAYMENT_TYPE", "DATE_1ST_ATTEMPT", "RESULT_1ST_ATTEMPT", "LATLONG_1ST_ATTEMPT", "DATE_2ND_ATTEMPT", "RESULT_2ND_ATTEMPT", "LATLONG_2ND_ATTEMPT", "DATE_LAST_ATTEMPT", "RESULT_LAST_ATTEMPT", "LATLONG_LAST_ATTEMPT", "PRA_RUNSHEET_NO", "PRA_RUNSHEET_NAME", "PRA_RUNSHEET_DATE", "CS3_DATE", "CONNOTE_RETURN_RT", "DATE_CONNOTE_RETURN_RT", "CONNOTE_RETURN_RF", "DATE_CONNOTE_RETURN_RF", "USER_CONNOTE", "USER_ZONE_CONNOTE", "CONFIRM_SHIPMENT_UNDEL", "TRANSIT_MANIFEST", "TRANSIT_MANIFEST_DATE", "TRANSIT_MANIFEST_USER", "IREG_MANIFEST", "IREG_CODE", "IREG_DATE", "URL_TTD", "URL_FOTO", "USER_OM", "USER_RECEIVING", "AGING_ONGOING", "CLAIM_NO", "CLAIM_DOC_NO", "CLAIM_DATE", "NO_CNOTE_FW", "1ST_HVO_NO", "1ST_HVO_DATE", "1ST_HVO_USER", "LAST_HVO_NO", "LAST_HVO_DATE", "LAST_HVO_USER", "MANIFEST_TRANSIT_SUBAGEN_NO", "MANIFEST_TRANSIT_SUBAGEN_DATE", "MANIFEST_INBOUND_SUBAGEN_NO", "MANIFEST_INBOUND_SUBAGEN_DATE", "BAG_NO", "LATEST_SM_NO", "LATEST_SM_DATE", "1ST_PREVIOUS_SM_NO", "1ST_PREVIOUS_SM_DATE", "2ND_PREVIOUS_SM_NO", "2ND_PREVIOUS_SM_DATE", "1ST_TRANSIT_MANIFEST_NO", "1ST_TRANSIT_MANIFEST_DATE", "2ND_TRANSIT_MANIFEST_NO", "2ND_TRANSIT_MANIFEST_DATE", "3RD_TRANSIT_MANIFEST_NO", "3RD_TRANSIT_MANIFEST_DATE", "LAST_TRANSIT_MANIFEST_NO", "LAST_TRANSIT_MANIFEST_DATE", "MTI_USER", "MTS_USER", "HO_COURIER_NO", "HO_COURIER_DATE", "WAREHOUSE_DATE", "OFFICE_DATE", "IRREG_REMAKS", "BPIK", "ZONE_USER_ENTRI", "CORRECT_DESTINATION", "CORRECT_SERVICE", "CORRECT_AMOUNT", "HACB_NO", "HACB_DATE", "HACB_USER", "HBAG_NO", "HBAG_DATE", "HBAG_USER", "PICKUP_DATE", "PICKUP_STATUS", "PICKUP_COURIER_ID", "ORIGIN_FW", "DEST_FW", "1ST_RUNSHEET_DATE", "1ST_RUNSHEET_COURIERID", "URL_CHAT", "SINGLE_LEG", "LAST_DATE_DO", "NO_RCW", "DATE_RCW", "USER_RCW", "DATE_LPR", "NO_LPR", "NO_RDO", "DATE_RDO", "NO_DO", "PROJECT_KR", "HO_OFFICE_NO", "HO_OFFICE_DATE", "LATEST_SM_ORIGIN", "LATEST_SM_DEST", "1ST_PREVIOUS_SM_ORIGIN", "1ST_PREVIOUS_SM_DEST", "2ND_PREVIOUS_SM_ORIGIN", "2ND_PREVIOUS_SM_DEST", "CODING_STATUS_FW", "DESC_STATUS_FW", "HBG_NO", "HBG_DATE", "TGL_TARIK_REPORT", "Jenis Pengiriman", "Status Receiving", "Status Outbound", "Status Inbound", "CEK_MANIFEST", "Status_RT", "Status_RT2", "Date Inbound Banmas", "User Inbound Banmas", "DEST_REV", "Cek Inbound Banmas", "Fix_Entry", "OM/HVO/HBG Date RT", "IM/HVI/PRA Date RT", "MTS Date RT", "MTI Date RT", "Return Date", "Return Date 2", "Considered Closed", "Return Date 3", "Return Date Ongoing", "Date R25", "Date R24"
        ]
        preferred = [column for column in ordered_columns if column in df.columns]
        remaining = [column for column in df.columns if column not in preferred]

        final_dates = [
            column for column in ("Date R25", "Date R24")
            if column in preferred or column in remaining
        ]
        preferred = [column for column in preferred if column not in final_dates]
        remaining = [column for column in remaining if column not in final_dates]
        return df.loc[:, preferred + remaining + final_dates]

    def process_rt(self, source_csv: Optional[str] = None) -> pd.DataFrame:
        """Main processing function for RT status."""
        if source_csv is None:
            df = self.load_rt_files()
        else:
            try:
                df = pd.read_csv(
                    source_csv,
                    encoding="utf-8-sig",
                    dtype={"AWB": str, "ID_ACCOUNT": str},
                    low_memory=False,
                )
            except UnicodeDecodeError:
                df = pd.read_csv(
                    source_csv,
                    encoding="cp1252",
                    dtype={"AWB": str, "ID_ACCOUNT": str},
                    low_memory=False,
                )
            df.columns = df.columns.str.replace("\ufeff", "", regex=False).str.strip()
        
        if df.empty:
            print("No data to process.")
            return df
        
        status_pod, posisi, hub_cgk = self.load_references()
        df = normalize_all_dates(df)
        df = self.initial_transforms(df)
        df = self.add_status_columns(df)
        df = self.add_block2_columns(df, status_pod)
        df = self.add_block3_columns(df, posisi, hub_cgk)
        df = self.add_block4_columns(df)
        df = self.clean_columns(df)
        return df

# Example usage:
# processor = RTStatusProcessor(
#     rt_folder=r"\\<SERVER_IP>\<SHARED_FOLDER>\RT",
#     status_pod_file=r"D:\<FOLDER_PATH>\Status POD.xlsx",
#     posisi_file=r"D:\<FOLDER_PATH>\Tabel_Reference_3.xlsx",
#     hub_file=r"D:\<FOLDER_PATH>\Tabel_HVO_HUB.xlsx"
# )
# result_df = processor.process_rt()
# result_df.to_excel(r"C:\Users\<USERNAME>\Desktop\RT_RESULT.xlsx", index=False)
