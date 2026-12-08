import os
import pandas as pd
import numpy as np
from typing import Optional
from parse_dates import normalize_all_dates

CLAIM_CODING_STATUS = {
    "C01": "Claim Missing",
    "C02": "Claim Damage",
}


def apply_claim_coding_status(coding: pd.Series, status: pd.Series) -> pd.Series:
    """Keep C01/C02 as Claim Missing / Claim Damage after FW and RT revisions."""
    result = status.copy()
    coding_text = coding.astype("string")
    if not coding_text.index.equals(result.index):
        coding_text = coding_text.reindex(result.index)
    for code, claim_status in CLAIM_CODING_STATUS.items():
        result = result.mask(coding_text.eq(code).fillna(False), claim_status)
    return result


class StatusProcessor:
    def __init__(self, status_pod_df: Optional[pd.DataFrame] = None, status_pod_excel_path: Optional[str] = None):
        """
        Initialize with the Status_POD DataFrame or path to Excel file.
        Expected columns in DataFrame: POD_CODE, Status POD Update, etc.
        """
        if status_pod_df is not None:
            self.status_pod_df = status_pod_df
        elif status_pod_excel_path is not None:
            self.status_pod_df = self.load_status_pod_from_excel(status_pod_excel_path)
        else:
            raise ValueError("Either status_pod_df or status_pod_excel_path must be provided")

    @staticmethod
    def load_status_pod_from_excel(file_path: str) -> pd.DataFrame:
        """Load Status_POD from Excel file."""
        df = pd.read_excel(file_path, sheet_name='Sheet 1', dtype={'POD_CODE': str})
        return df

    def load_data(self, path: str) -> pd.DataFrame:
        """Load CSV data from a file or from all CSV files inside a directory."""

        def read_single_csv(file_path):
            try:
                df = pd.read_csv(file_path, delimiter=',', encoding='utf-8-sig', header=0)
            except UnicodeDecodeError:
                try:
                    df = pd.read_csv(file_path, delimiter=',', encoding='cp1252', header=0)
                except UnicodeDecodeError:
                    df = pd.read_csv(file_path, delimiter=',', encoding='latin1', header=0)

            df.columns = df.columns.str.strip()

            if 'AWB' in df.columns:
                df['AWB'] = df['AWB'].astype('string')
            else:
                print(f"WARNING: Column 'AWB' not found in {file_path}")
                print("Columns:", df.columns.tolist())

            return df

        # =============================
        # CASE 1 : path adalah FILE
        # =============================
        if os.path.isfile(path):

            df = read_single_csv(path)

        # =============================
        # CASE 2 : path adalah DIRECTORY
        # =============================
        elif os.path.isdir(path):

            files = [
                os.path.join(path, f)
                for f in os.listdir(path)
                if f.lower().endswith(".csv")
            ]

            if not files:
                raise ValueError(f"No CSV files found in directory: {path}")

            dfs = []

            for f in files:
                print("Loading:", f)
                dfs.append(read_single_csv(f))

            df = pd.concat(dfs, ignore_index=True)

        else:
            raise ValueError(f"Path not found: {path}")

        return df

    def initial_transforms(self, df: pd.DataFrame) -> pd.DataFrame:
        """Perform initial transformations: add CONTACT and NOTELP, replace empty strings with NaN."""
        df = df.copy()
        df = df.replace('', np.nan)
        df['CONTACT'] = '*****'
        df['NOTELP'] = '*****'
        return df

    def add_status_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Vectorized computation of the various status columns (matches fix script)."""
        df = df.copy()

        df["Jenis Pengiriman"] = np.where(
            (df["ORIGIN"].isna()) | (df["DEST"].isna()),
            None,
            np.where(
                df["DEST"].str[:3] == df["ORIGIN"].str[:3],
                "Intracity",
                "Domestik"
            )
        )

        df["Status Receiving"] = np.select(
            [
                df["TGL_ENTRY"].isna(),
                df["RECEIVING"].notna(),
                (df["RECEIVING"].isna()) & (df["HBAG_NO"].notna()),
                (df["RECEIVING"].isna()) & (df["CODING"] == "CL1")
            ],
            [
                "Invalid AWB",
                "Receiving",
                "Hbag",
                "Auto Closed Origin (CL1)"
            ],
            default="Un Receiving"
        )

        df["Status Outbound"] = np.select(
            [
                df["IREG_MANIFEST"].notna(),
                df["OUTBOUND_MANIFEST"].notna(),
                (df["HVO_NO"].notna()) & (df["Jenis Pengiriman"] == "Intracity")
            ],
            [
                "Outbound X-Ray",
                "Outbound",
                "HVO"
            ],
            default="Un Manifest"
        )

        df["Status Inbound"] = np.select(
            [
                df["INBOUND_MANIFEST"].notna(),
                df["PRA_RUNSHEET_NO"].notna(),
                df["MANIFEST_INBOUND_SUBAGEN_NO"].notna(),
                df["MANIFEST_TRANSIT_SUBAGEN_NO"].notna(),
                df["NO_CNOTE_FW"].notna(),
                df["HVI_NO"].fillna("").str[:3] == df["DEST"].fillna("").str[:3]
            ],
            [
                "Inbound",
                "Pra-Runsheet",
                "Inbound MTI",
                "Inbound MTS",
                "Inbound FW",
                "HVI"
            ],
            default="Un Inbound"
        )

        df["CEK_MANIFEST"] = np.select(
            [
                df["Status Inbound"] != "Un Inbound",
                (df["Status Inbound"] == "Un Inbound") & (df["Status Outbound"] != "Un Manifest"),
                (df["Status Inbound"] == "Un Inbound") & (df["Status Outbound"] == "Un Manifest") & (df["Status Receiving"] == "Receiving"),
                (df["Status Inbound"] == "Un Inbound") & (df["Status Outbound"] == "Un Manifest") & (df["Status Receiving"] == "Hbag")
            ],
            [
                "Inbound",
                "On Forward Destination",
                "Un Manifest",
                "Un Receiving"
            ],
            default=df["Status Receiving"]
        )

        coding = df["CODING"]
        fw_coding = df["CODING_STATUS_FW"]
        claim_coding = coding.astype("string").isin(CLAIM_CODING_STATUS)
        df["NEWCODING"] = np.where(
            claim_coding,
            coding,
            np.where(fw_coding.notna(), fw_coding, coding),
        )

        return df

    def merge_status_pod(self, df: pd.DataFrame) -> pd.DataFrame:
        """Merge with Status_POD for Status POD Update and Status Irregularity."""
        df = df.copy()
        df['NEWCODING'] = df['NEWCODING'].astype('string')
        df['IREG_CODE'] = df['IREG_CODE'].astype('string')
        status_pod = self.status_pod_df.copy()
        status_pod['POD_CODE'] = status_pod['POD_CODE'].astype('string')
        
        # Power Query uses exact joins and preserves duplicate reference rows.
        status_pod_update = status_pod[['POD_CODE', 'Status POD Update']]
        df = df.merge(status_pod_update, left_on='NEWCODING', right_on='POD_CODE', how='left')
        df = df.drop(columns=['POD_CODE'], errors='ignore')
        
        # Merge for Status Irregularity - select only necessary columns and rename
        status_irregularity = status_pod[['POD_CODE', 'Status POD Update']]
        status_irregularity = status_irregularity.rename(columns={'Status POD Update': 'Status Irregularity'})
        df = df.merge(status_irregularity, left_on='IREG_CODE', right_on='POD_CODE', how='left')
        df = df.drop(columns=['POD_CODE'], errors='ignore')
        
        return df

    def apply_revisions(self, df: pd.DataFrame) -> pd.DataFrame:
        """Apply vectorized revision logic identical to process_status_fix."""
        df = df.copy()
        date_runsheet = pd.to_datetime(df["DATE_RUNSHEET"], errors="coerce").dt.date
        report_date = pd.to_datetime(df["TGL_TARIK_REPORT"], errors="coerce").dt.date

        status = df["Status POD Update"].astype(object).copy()

        # REVISI CL1
        status = status.mask(
            (status == "Auto Closed Origin (CL1)") & (df["CEK_MANIFEST"] == "Inbound"),
            "Open POD",
        )
        status = status.mask(
            (status == "Auto Closed Origin (CL1)") & (df["CEK_MANIFEST"] == "On Forward Destination"),
            "On Forward Destination",
        )

        # REVISI INVALID
        status = status.mask(
            df["Status Receiving"] == "Invalid AWB",
            "Invalid AWB",
        )

        # REVISI STATUS ORIGIN
        origin_status = status.copy()
        origin_revisable = origin_status.isna() | origin_status.eq("Auto Closed Origin (CL1)")
        cancel_is_null = df["AWB_CANCEL"].isna()
        status = origin_status.mask(
            origin_revisable & (df["AWB_CANCEL"] == "Y"),
            "AWB Cancel",
        )
        status = status.mask(
            origin_revisable & cancel_is_null & (df["NEWCODING"] == "CL1"),
            "Auto Closed Origin (CL1)",
        )
        status = status.mask(
            origin_revisable
            & cancel_is_null
            & (df["NEWCODING"] != "CL1")
            & (df["CEK_MANIFEST"] != "Inbound")
            & (df["Status Irregularity"] == "Tidak Lolos X-Ray"),
            "Problem X-Ray",
        )
        status = status.mask(
            origin_revisable
            & cancel_is_null
            & (df["NEWCODING"] != "CL1")
            & (df["CEK_MANIFEST"] != "Inbound")
            & (df["Status Irregularity"] != "Tidak Lolos X-Ray"),
            df["CEK_MANIFEST"],
        )

        # REVISI OPEN POD
        open_status = status.copy()
        status = open_status.mask(
            open_status.isna() & date_runsheet.isna(),
            "Un Runsheet",
        )
        status = status.mask(
            open_status.isna()
            & df["RUNSHEET_NO"].notna()
            & (date_runsheet >= report_date),
            "On Delivery",
        )
        status = status.mask(
            open_status.isna()
            & df["RUNSHEET_NO"].notna()
            & (date_runsheet < report_date),
            "Open POD",
        )

        # REVISI UN RUNSHEET
        status = status.mask(
            (status == "Un Runsheet")
            & df["MANIFEST_TRANSIT_SUBAGEN_NO"].notna(),
            "On Forward to Last Destination City",
        )

        # REVISI UNDEL
        status = status.mask(
            (status == "Undel")
            & (date_runsheet > report_date),
            "On Delivery",
        )

        # REVISI HOLD WH
        hold_confirmation = df["CONFIRM_SHIPMENT_UNDEL"].astype("string")
        status = status.mask(
            (status == "Undel")
            & hold_confirmation.str.contains("WH", na=False),
            "Hold WH Destination",
        )

        # REVISI IRREG (FINAL)
        exclude_status = [
            "Rejection Return",
            "Return Shipper",
            "Destroyed",
            "Auto Closed Breach (D25,D26)",
            "Success",
            "Claim Damage",
            "RU Origin",
        ]
        status = status.mask(
            (df["Status Irregularity"].isin(["Damage", "Missing"]))
            & (df["CEK_MANIFEST"] != "Inbound")
            & (~status.isin(exclude_status)),
            df["Status Irregularity"],
        )

        # REVISI ON FORWARD DESTINATION
        on_forward = status == "On Forward Destination"
        status = status.mask(
            on_forward
            & df["INBOUND_MANIFEST"].isna()
            & df["TRANSIT_MANIFEST_DATE"].notna(),
            "On Forward Destination (Origin)",
        )
        status = status.mask(
            on_forward & ~(df["INBOUND_MANIFEST"].isna() & df["TRANSIT_MANIFEST_DATE"].notna()),
            "On Forward Destination (Uninbound)",
        )

        if "CODING" in df.columns:
            status = apply_claim_coding_status(df["CODING"], status)

        df["Status_Update"] = status
        return df

    def clean_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Remove intermediate columns and reorder."""
        columns_to_remove = [
            "Revisi Hold WH", "Revisi Irreg", "Revisi OFD", "Jenis Pengiriman", "Status Receiving", "Status Outbound",
            "Status Inbound", "CEK_MANIFEST", "NEWCODING", "Status POD Update", 
            "Status Irregularity", "Revisi CL1", "Revisi Invalid", "Revisi Status Origin", 
            "Revisi Status Open POD", "Revisi Undel", "Revisi Status Un Runsheet"
        ]
        df = df.drop(columns=columns_to_remove, errors='ignore')
        
        # Reorder columns as in the original
        ordered_columns = [
            "AWB", "ID_ACCOUNT", "SHIPPER_NAME", "TGL_ENTRY", "CONSIGNEE_NAME", "ADDR1", "ADDR2", "ADDR3", 
            "CONTACT", "NOTELP", "NOREF", "ORIGIN", "DEST", "SERVICE", "QTY", "WEIGHT", "GOODS_DESCR", 
            "INSURANCE_ID", "GOODS_VALUE", "INSURANCE_VALUE(+)", "AMOUNT", "INTRUCTION", "NOTICE", 
            "HOLD_REASON", "RECEIVING", "RECEIVING_DATE", "OUTBOUND_MANIFEST", "OUTBOUND_MANIFEST_DATE", 
            "INBOUND_MANIFEST", "USER_IM", "INBOUND_MANIFEST_DATE", "MANIFEST_TRANSIT_AGEN", "DATE_TRANSIT", 
            "HVO_NO", "HVO_DATE", "HVO_HUB", "HVO_HUB_NAME", "HVO_HUB_DESTINATION", "HVO_HUB_DESTINATION_NAME", 
            "HVI_NO", "HVI_DATE", "RUNSHEET_NO", "DATE_RUNSHEET", "RUNSHEET_COURIER_ID", "RUNSHEET_COURIER_NAME", 
            "CODING", "STATUS_POD", "Status_Update", "TGL_RECEIVED", "STATUS_LATITUDE", "STATUS_LONGITUDE", 
            "AGING", "ETD", "SLA", "CARRER", "RECEIVED/REASON", "TGL_UPDATE_STATUS_POD", "WUS_OUTGOING_CODE", 
            "WUS_REMARKS", "WUS_DATE", "INVOICED", "AWB_CANCEL", "COD_FLAG", "BILNOTE_FLAG", "BILNOTE_AMOUNT", 
            "REFNO_UOB", "SCO_NO", "WO/DO/PO", "NO_INVOICE", "PAYMENT_TYPE", "DATE_1ST_ATTEMPT", 
            "RESULT_1ST_ATTEMPT", "LATLONG_1ST_ATTEMPT", "DATE_2ND_ATTEMPT", "RESULT_2ND_ATTEMPT", 
            "LATLONG_2ND_ATTEMPT", "DATE_LAST_ATTEMPT", "RESULT_LAST_ATTEMPT", "LATLONG_LAST_ATTEMPT", 
            "PRA_RUNSHEET_NO", "PRA_RUNSHEET_NAME", "PRA_RUNSHEET_DATE", "CS3_DATE", "CONNOTE_RETURN_RT", 
            "DATE_CONNOTE_RETURN_RT", "CONNOTE_RETURN_RF", "DATE_CONNOTE_RETURN_RF", "USER_CONNOTE", 
            "USER_ZONE_CONNOTE", "CONFIRM_SHIPMENT_UNDEL", "TRANSIT_MANIFEST", "TRANSIT_MANIFEST_DATE", 
            "TRANSIT_MANIFEST_USER", "IREG_MANIFEST", "IREG_CODE", "IREG_DATE", "URL_TTD", "URL_FOTO", 
            "USER_OM", "USER_RECEIVING", "AGING_ONGOING", "CLAIM_NO", "CLAIM_DOC_NO", "CLAIM_DATE", 
            "NO_CNOTE_FW", "ORIGIN_FW", "DEST_FW", "CODING_STATUS_FW", "DESC_STATUS_FW", "HBG_NO", 
            "HBG_DATE", "1ST_HVO_NO", "1ST_HVO_DATE", "1ST_HVO_USER", "LAST_HVO_NO", "LAST_HVO_DATE", 
            "LAST_HVO_USER", "MANIFEST_TRANSIT_SUBAGEN_NO", "MANIFEST_TRANSIT_SUBAGEN_DATE", 
            "MANIFEST_INBOUND_SUBAGEN_NO", "MANIFEST_INBOUND_SUBAGEN_DATE", "BAG_NO", "LATEST_SM_NO", 
            "LATEST_SM_DATE", "1ST_PREVIOUS_SM_NO", "1ST_PREVIOUS_SM_DATE", "2ND_PREVIOUS_SM_NO", 
            "2ND_PREVIOUS_SM_DATE", "1ST_TRANSIT_MANIFEST_NO", "1ST_TRANSIT_MANIFEST_DATE", 
            "2ND_TRANSIT_MANIFEST_NO", "2ND_TRANSIT_MANIFEST_DATE", "3RD_TRANSIT_MANIFEST_NO", 
            "3RD_TRANSIT_MANIFEST_DATE", "LAST_TRANSIT_MANIFEST_NO", "LAST_TRANSIT_MANIFEST_DATE", 
            "MTI_USER", "MTS_USER", "HO_COURIER_NO", "HO_COURIER_DATE", "WAREHOUSE_DATE", "OFFICE_DATE", 
            "IRREG_REMAKS", "BPIK", "ZONE_USER_ENTRI", "CORRECT_DESTINATION", "CORRECT_SERVICE", 
            "CORRECT_AMOUNT", "HACB_NO", "HACB_DATE", "HACB_USER", "HBAG_NO", "HBAG_DATE", "HBAG_USER", 
            "PICKUP_DATE", "PICKUP_STATUS", "PICKUP_COURIER_ID", "1ST_RUNSHEET_DATE", "1ST_RUNSHEET_COURIERID", 
            "URL_CHAT", "SINGLE_LEG", "LAST_DATE_DO", "NO_RCW", "DATE_RCW", "USER_RCW", "DATE_LPR", 
            "NO_LPR", "NO_RDO", "DATE_RDO", "NO_DO", "PROJECT_KR", "HO_OFFICE_NO", "HO_OFFICE_DATE", 
            "LATEST_SM_ORIGIN", "LATEST_SM_DEST", "1ST_PREVIOUS_SM_ORIGIN", "1ST_PREVIOUS_SM_DEST", 
            "2ND_PREVIOUS_SM_ORIGIN", "2ND_PREVIOUS_SM_DEST", "TGL_TARIK_REPORT"
        ]
        existing_cols = [c for c in ordered_columns if c in df.columns]
        remaining_cols = [c for c in df.columns if c not in existing_cols]
        return df.loc[:, existing_cols + remaining_cols]

    def process_status(self, file_path: str) -> pd.DataFrame:
        """Main processing function."""
        df = self.load_data(file_path)
        df = normalize_all_dates(df)
        df = self.initial_transforms(df)
        df = self.add_status_columns(df)
        df = self.merge_status_pod(df)
        df = self.apply_revisions(df)
        df = self.clean_columns(df)
        return df

# Example usage:
# Option 1: Provide DataFrame directly
# status_pod_df = pd.DataFrame({'POD_CODE': [...], 'Status POD Update': [...]})
# processor = StatusProcessor(status_pod_df=status_pod_df)

# Option 2: Provide path to Excel file
# processor = StatusProcessor(
#     status_pod_excel_path=r"\\<SERVER_IP>\D\<FOLDER_PATH>\Status POD.xlsx"
# )

# Then process
# result_df = processor.process_status(
#     r"D:\<USER>\<PROJECT_FOLDER>\data AWB.csv"
# )
