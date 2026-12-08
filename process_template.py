import pandas as pd
import numpy as np
import time
import os
from typing import Optional
from datetime import datetime
from template_saver import (
    TemplateSaver, excel_date_format, find_formula_cells, text_cell,
    DATE_NUMBER_FORMATS, DEFAULT_DATETIME_FORMAT
)
from parse_dates import normalize_all_dates, try_parse_column
from process_status import apply_claim_coding_status

class TemplateProcessor:
    MAX_RT_JOIN_ROWS = 10_000_000
    MAX_RT_JOIN_MULTIPLIER = 20
    POWER_QUERY_INTEGER_COLUMNS = (
        "QTY",
        "GOODS_VALUE",
        "INSURANCE_VALUE(+)",
        "AMOUNT",
        "AGING",
        "ETD",
        "SLA",
        "BILNOTE_AMOUNT",
        "AGING_ONGOING",
        "CORRECT_AMOUNT",
        "CLOSING_OTS",
    )
    POWER_QUERY_NUMBER_COLUMNS = (
        "WEIGHT",
        "STATUS_LATITUDE",
        "STATUS_LONGITUDE",
    )

    def __init__(self, df_awb: pd.DataFrame, df_rt: Optional[pd.DataFrame], ref_file: str, output_file: Optional[str] = None, split_by_status: bool = False, split_by_periode: bool = False, output_format: str = 'excel', base_dir: Optional[str] = None):
        """
        Initialize with DataFrames and reference file.
        output_format: 'excel' or 'csv' - csv is faster for splitting operations
        """
        self.df_awb = df_awb
        self.df_rt = pd.DataFrame() if df_rt is None else df_rt
        self.ref_file = ref_file
        self.output_file = output_file
        self.split_by_status = split_by_status
        self.split_by_periode = split_by_periode
        self.output_format = output_format.lower()
        self.base_dir = base_dir

    def convert_power_query_numeric_columns(
        self, df: pd.DataFrame
    ) -> pd.DataFrame:
        """Apply the Power Query numeric type contract."""
        result = df.copy()

        for column in (
            self.POWER_QUERY_INTEGER_COLUMNS
            + self.POWER_QUERY_NUMBER_COLUMNS
        ):
            if column not in result.columns:
                continue

            normalized = (
                result[column]
                .astype("string")
                .str.strip()
                .str.lstrip("'")
                .str.strip()
                .replace("", pd.NA)
            )
            numeric = pd.to_numeric(normalized, errors="coerce")
            invalid_mask = normalized.notna() & numeric.isna()

            if invalid_mask.any():
                invalid_samples = (
                    result.loc[invalid_mask, column]
                    .astype("string")
                    .drop_duplicates()
                    .head(5)
                    .tolist()
                )
                raise ValueError(
                    f"Power Query numeric column {column} has invalid "
                    f"values: {', '.join(invalid_samples)}"
                )

            if column in self.POWER_QUERY_INTEGER_COLUMNS:
                result[column] = numeric.round().astype("Int64")
            else:
                result[column] = numeric.astype("Float64")

        return result

    def load_references(self) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Load reference Excel sheets."""
        shipper_group = pd.read_excel(self.ref_file, sheet_name="ACC & SHIPPER GROUPING")
        coding_undel = pd.read_excel(self.ref_file, sheet_name="Coding Undel")
        tabel_zona = pd.read_excel(self.ref_file, sheet_name="ZONA")
        pod_cod_ccc = pd.read_excel(self.ref_file, sheet_name="STATUS_CCC", header=1)
        user_entry = pd.read_excel(self.ref_file, sheet_name="USER ENTRY")
        posisi = pd.read_excel(self.ref_file, sheet_name="posisisis")

        for df in [shipper_group, coding_undel, tabel_zona, pod_cod_ccc, user_entry, posisi]:
            df.columns = df.columns.str.strip()

        return shipper_group, coding_undel, tabel_zona, pod_cod_ccc, user_entry, posisi

    def process_awb(self, awb: pd.DataFrame, tabel_zona: pd.DataFrame, coding_undel: pd.DataFrame, shipper_group: pd.DataFrame, user_entry: pd.DataFrame, pod_cod_ccc: pd.DataFrame) -> pd.DataFrame:
        """Process AWB data: merges and additions."""
        awb = awb.copy()

        # VLOOKUP DEST
        awb = awb.merge(
            tabel_zona[["DEST", "3 LC", "NAMA KAB/KOTA 2", "REGION", "ZONA"]],
            on="DEST",
            how="left"
        )
        awb.rename(columns={"3 LC": "3 LC DEST"}, inplace=True)

        # REVISI REGIONAL
        awb["REGIONAL"] = np.where(
            awb["3 LC DEST"].isin(["KOE", "AMI"]),
            "Regional Jatim KOE AMI",
            awb["REGION"]
        )

        # 1ST ATTEMPT DATE
        awb["1ST_ATTEMPT_DATE"] = np.where(
            awb["DATE_1ST_ATTEMPT"].isna() & (awb["Status_Update"] == "Success"),
            awb["TGL_RECEIVED"],
            awb["DATE_1ST_ATTEMPT"]
        )

        # CODING UNDEL
        awb["CODING_UNDEL"] = (
            awb["RESULT_LAST_ATTEMPT"]
            .combine_first(awb["RESULT_2ND_ATTEMPT"])
            .combine_first(awb["RESULT_1ST_ATTEMPT"])
        )

        awb["CODING_UNDEL"] = awb["CODING_UNDEL"].astype("string")
        coding_undel = coding_undel.copy()
        coding_undel["Coding Undel"] = coding_undel["Coding Undel"].astype("string")

        awb = awb.merge(
            coding_undel[["Coding Undel", "Remark_English"]],
            left_on="CODING_UNDEL",
            right_on="Coding Undel",
            how="left"
        )
        awb.rename(columns={"Remark_English": "REASON RETURN"}, inplace=True)

        # PERIODE
        awb["TGL_ENTRY"], _ = try_parse_column(awb["TGL_ENTRY"], "TGL_ENTRY")
        awb["PERIODE"] = (
            awb["TGL_ENTRY"].dt.month.astype("Int64").astype("string")
            + "."
            + awb["TGL_ENTRY"].dt.month_name()
            + " "
            + awb["TGL_ENTRY"].dt.year.astype("Int64").astype("string")
        )
        sunday_week = awb["TGL_ENTRY"].dt.strftime("%U").astype("Int64").clip(lower=1)
        awb["PERIODE_WEEK"] = "WEEK " + sunday_week.astype(str)

        # PAYMENT METHOD
        awb["PAYMENT_METHODE"] = np.where(
            awb["COD_FLAG"] == "Y",
            "COD",
            "NON COD"
        )

        # VLOOKUP SHIPPER
        industry_column = next(
            (column for column in ("CUST_INDUSTRY_NEW", "INDUSTRI_NEW") if column in shipper_group.columns),
            None,
        )
        grouping_column = next(
            (column for column in ("BIG_GROUPING_CUST", "CUST_GROUP") if column in shipper_group.columns),
            None,
        )
        shipper_columns = [
            "CUST_ID_2", "CUST_NAME_GROUPING",
            "PIC_NAME_NEW RELATION", "PIC SUPPORT DATA", "CATEGORY",
            "REFERENCE CUST CCC",
        ]
        if industry_column:
            shipper_columns.append(industry_column)
        if grouping_column:
            shipper_columns.append(grouping_column)
        awb = awb.merge(
            shipper_group[shipper_columns],
            left_on="ID_ACCOUNT",
            right_on="CUST_ID_2",
            how="left"
        )
        awb.rename(columns={
            "CUST_NAME_GROUPING": "GROUPING_SHIPPER",
            "CUST_INDUSTRY_NEW": "CUST_INDUSTRY",
            "INDUSTRI_NEW": "CUST_INDUSTRY",
            "CUST_GROUP": "BIG_GROUPING_CUST",
        }, inplace=True)

        # USER ENTRY
        awb = awb.merge(
            user_entry[["USER ID", "UNIT", "DEPT"]],
            left_on="USER_CONNOTE",
            right_on="USER ID",
            how="left"
        )

        awb["UNIT"] = awb["UNIT"].fillna("NON CCC")
        awb["DEPT"] = awb["DEPT"].fillna("NON CCC")

        # POD CCC
        awb["CODING"] = awb["CODING"].astype("string")
        pod_cod_ccc = pod_cod_ccc.copy()
        pod_cod_ccc["CODE"] = pod_cod_ccc["CODE"].astype("string")

        awb = awb.merge(
            pod_cod_ccc[["CODE", "CATEGORY"]],
            left_on="CODING",
            right_on="CODE",
            how="left",
            suffixes=("", "_POD")
        )

        awb["STATUS_VERSI_CCC"] = awb["CATEGORY_POD"]
        awb.drop(columns=["CATEGORY_POD", "CODE"], inplace=True)

        return awb

    def merge_rt(self, awb: pd.DataFrame, rt: pd.DataFrame, posisi: pd.DataFrame, tabel_zona: pd.DataFrame) -> pd.DataFrame:
        """Merge with RT and add final status."""

        awb = awb.copy()
        rt = rt.copy()
        rt_columns = {
            "AWB - Copy": "AWB - Copy",
            "ORIGIN": "ORIGIN RT",
            "Status_RT2": "Status RT",
            "DEST_REV": "DEST RT 2",
            "CEK_MANIFEST": "Cek Manifest RT",
            "Return Date Ongoing": "Return Date",
            "CODING": "CODING_RT",
            "RECEIVED/REASON": "RECEIVED/REASON_RT",
        }
        rt_selected = rt.reindex(columns=rt_columns).rename(columns=rt_columns)
        awb["CONNOTE_RETURN_RT"] = awb["CONNOTE_RETURN_RT"].astype("string")
        rt_selected["AWB - Copy"] = rt_selected["AWB - Copy"].astype("string")

        left_valid_mask = (
            awb["CONNOTE_RETURN_RT"].notna()
            & awb["CONNOTE_RETURN_RT"].ne("")
        )
        right_valid_mask = (
            rt_selected["AWB - Copy"].notna()
            & rt_selected["AWB - Copy"].ne("")
        )
        excluded_left = int((~left_valid_mask).sum())
        excluded_right = int((~right_valid_mask).sum())
        if excluded_left or excluded_right:
            print(
                "RT merge excluded null/empty keys: "
                f"AWB={excluded_left:,}, RT={excluded_right:,}"
            )

        awb["__rt_left_order"] = np.arange(len(awb), dtype=np.int64)
        awb_valid = awb.loc[left_valid_mask]
        awb_without_key = awb.loc[~left_valid_mask].copy()
        rt_valid = rt_selected.loc[right_valid_mask]

        valid_right_keys = pd.Index(rt_valid["AWB - Copy"].unique())
        matched_left_mask = awb_valid["CONNOTE_RETURN_RT"].isin(
            valid_right_keys
        )
        matched_left_rows = int(matched_left_mask.sum())
        unmatched_left_rows = len(awb_valid) - matched_left_rows
        if rt_valid.empty:
            print(
                "RT dataset has no valid keys; using non-RT fallback "
                f"for {len(awb):,} AWB rows"
            )
        elif len(awb_valid):
            unmatched_samples = (
                awb_valid.loc[
                    ~matched_left_mask, "CONNOTE_RETURN_RT"
                ]
                .drop_duplicates()
                .head(5)
                .tolist()
            )
            sample_text = ", ".join(map(str, unmatched_samples))
            print(
                "RT exact coverage: "
                f"keys={len(awb_valid):,}, "
                f"matched={matched_left_rows:,}, "
                f"unmatched={unmatched_left_rows:,}; "
                f"unmatched sample={sample_text or 'none'}"
            )
            if matched_left_rows == 0:
                raise ValueError(
                    "RT merge has zero exact coverage for non-empty "
                    "CONNOTE_RETURN_RT keys. Unmatched sample: "
                    f"{sample_text or 'none'}"
                )

        left_counts = awb_valid["CONNOTE_RETURN_RT"].value_counts()
        right_counts = rt_valid["AWB - Copy"].value_counts()
        matched_counts = left_counts.to_frame("left").join(
            right_counts.to_frame("right"), how="inner"
        )
        matched_counts["rows"] = matched_counts["left"] * matched_counts["right"]
        expanded_match_left_rows = int(
            left_counts.reindex(matched_counts.index, fill_value=0).sum()
        )
        projected_rows = (
            int(matched_counts["rows"].sum())
            + (len(awb_valid) - expanded_match_left_rows)
            + len(awb_without_key)
        )
        join_limit = max(
            self.MAX_RT_JOIN_ROWS,
            self.MAX_RT_JOIN_MULTIPLIER * max(len(awb), 1),
        )
        if projected_rows > join_limit:
            top_keys = matched_counts.nlargest(5, "rows")
            details = ", ".join(
                f"{key!s}={int(row.rows):,}"
                for key, row in top_keys.iterrows()
            )
            raise ValueError(
                "RT merge projected "
                f"{projected_rows:,} output rows, exceeding limit "
                f"{join_limit:,}. Top duplicate keys: {details or 'none'}"
            )

        awb_valid = awb_valid.merge(
            rt_valid,
            left_on="CONNOTE_RETURN_RT",
            right_on="AWB - Copy",
            how="left",
            sort=False,
        )
        awb_without_key = awb_without_key.merge(
            rt_valid.iloc[0:0],
            left_on="CONNOTE_RETURN_RT",
            right_on="AWB - Copy",
            how="left",
            sort=False,
        )
        awb = pd.concat(
            [awb_valid, awb_without_key],
            ignore_index=True,
            sort=False,
        )
        awb.sort_values("__rt_left_order", kind="stable", inplace=True)
        awb.drop(columns=["__rt_left_order"], inplace=True)
        awb.reset_index(drop=True, inplace=True)

        awb["Update Status by RT"] = np.where(
            awb["Status RT"].notna(),
            awb["Status RT"],
            awb["STATUS_POD_UPDATE"]
        )
        if "CODING" in awb.columns:
            awb["Update Status by RT"] = apply_claim_coding_status(
                awb["CODING"], awb["Update Status by RT"]
            )

        awb = awb.merge(
            posisi[["Status", "Posisi after RT", "Posisi after RT2"]],
            left_on="Update Status by RT",
            right_on="Status",
            how="left"
        )
        awb.drop(columns=["Status"], inplace=True)

        # Update Status by RT
        # Posisi 3
        awb["Posisi 3"] = awb["Posisi after RT"]

        # Revisi Posisi (Posisi 4)
        mask_damage = (
            (awb["Update Status by RT"] == "Damage") &
            (awb["IREG_CODE"].isin(["PS1", "PS4", "C01"]))
        )

        awb["RESPONCIBILITY"] = awb["Posisi 3"]
        awb.loc[mask_damage, "RESPONCIBILITY"] = "Origin"

        # DEST RT (revisi CCC)
        awb["DEST RT"] = awb["DEST RT 2"].astype("object")
        mask_dest_rt_ccc = awb["DEST RT 2"].eq("CCC").fillna(False)
        awb.loc[mask_dest_rt_ccc, "DEST RT"] = "CGK10000"

        # Posisi Last Status
        awb["Posisi Last Status"] = awb["Posisi after RT2"]

        # 3LC Last Status
        cond1 = (awb["STATUS_POD_UPDATE"] == "RU Origin belum berangkat") | awb["Update Status by RT"].isin([
            "RU Origin Belum Berangkat",
            "RU Origin - On Forward"
        ])

        awb["3LC Last Status"] = np.select(
            [
                cond1,
                awb["Posisi Last Status"] == "Origin",
                awb["Posisi Last Status"] == "Destination",
                (awb["Posisi Last Status"] == "Destination Return") & awb["DEST RT"].notna(),
                (awb["Posisi Last Status"] == "Destination Return") & awb["DEST RT"].isna(),
                awb["DEST RT"].notna() & awb["ORIGIN"].isna()
            ],
            [
                awb["ORIGIN RT"],
                awb["ORIGIN"],
                awb["DEST"],
                awb["DEST RT"],
                awb["ORIGIN"],
                "Invalid AWB"
            ],
            default=None
        )

        awb = awb.merge(
            tabel_zona[["DEST", "3 LC", "REGION", "ZONA"]],
            left_on="3LC Last Status",
            right_on="DEST",
            how="left",
            suffixes=("", "_LS")
        )

        awb.rename(columns={"3 LC": "3 LC LS", "ZONA_LS": "Zona Last Status"}, inplace=True)
        if "REGION_LS" in awb.columns:
            awb.rename(columns={"REGION_LS": "Regional Last Status"}, inplace=True)
        else:
            awb.rename(columns={"REGION": "Regional Last Status"}, inplace=True)

        awb = awb.merge(
            posisi[["Status", "GROUPING_OTS"]],
            left_on="Update Status by RT",
            right_on="Status",
            how="left",
        )
        awb.drop(columns=["Status"], inplace=True)

        return awb
    
    def revise_status_pod_non_rt(self, awb: pd.DataFrame) -> pd.DataFrame:
        """Replicate PowerQuery logic for STATUS_POD_UPDATE non RT."""
        
        awb = awb.copy()

        # STATUS_POD_UPDATE non RT 1
        awb["Status_Update2"] = awb["Status_Update"]

        mask_ring1 = (awb["Status_Update"] == "Un Runsheet") & (awb["ZONA"] == "A")
        mask_ring2 = (awb["Status_Update"] == "Un Runsheet") & (~awb["ZONA"].eq("A"))

        awb.loc[mask_ring1, "Status_Update2"] = "Un Runsheet Ring 1"
        awb.loc[mask_ring2, "Status_Update2"] = "Un Runsheet Ring 2"

        # STATUS_POD_UPDATE non RT 2
        mask_bca = (
            (awb["Status_Update2"] == "Hold WH Destination") &
            (awb["BIG_GROUPING_CUST"] == "BANK BCA")
        )

        awb["STATUS_POD_UPDATE"] = awb["Status_Update2"]
        awb.loc[mask_bca, "STATUS_POD_UPDATE"] = "BCA Hold WH"
        if "CODING" in awb.columns:
            awb["STATUS_POD_UPDATE"] = apply_claim_coding_status(
                awb["CODING"], awb["STATUS_POD_UPDATE"]
            )

        return awb

    def add_final_columns(self, awb: pd.DataFrame) -> pd.DataFrame:
        """Add OTS by CT, PERIODE_OTS and CLOSING_OTS."""
        
        awb = awb.copy()

        # ======================
        # OTS BY CT
        # ======================

        awb["OTS by CT"] = awb["GROUPING_OTS"]

        mask_lazada = awb["BIG_GROUPING_CUST"] == "LAZADA"

        mask_d25 = (
            (awb["BIG_GROUPING_CUST"] != "LAZADA") &
            (awb["Update Status by RT"] == "Auto Closed Breach (D25,D26)") &
            (awb["CODING"] == "D25")
        )

        mask_d37 = (
            (awb["BIG_GROUPING_CUST"] != "LAZADA") &
            (awb["Update Status by RT"] == "Auto Closed Breach (D25,D26)") &
            (awb["CODING"] == "D37")
        )

        mask_cr1 = (
            (awb["BIG_GROUPING_CUST"] != "LAZADA") &
            (awb["Update Status by RT"] == "Process Return_Auto Closed Breach (D25,D26)") &
            (awb["CODING"] == "CR1")
        )

        awb.loc[mask_lazada | mask_d25 | mask_d37 | mask_cr1, "OTS by CT"] = "Closed"

        # ======================
        # DATE
        # ======================

        awb["DATE"], _ = try_parse_column(awb["TGL_ENTRY"], "DATE")
        awb["DATE"] = awb["DATE"].dt.normalize()
        day = awb["DATE"].dt.day

        # ======================
        # PERIODE OTS
        # ======================

        awb["PERIODE_OTS"] = np.select(
            [
                day.between(1,3),
                day.between(4,6),
                day.between(7,9),
                day.between(10,12),
                day.between(13,15),
                day.between(16,18),
                day.between(19,21),
                day.between(22,24),
                day.between(25,27),
                day.between(28,31),
            ],
            [
                "01-03","04-06","07-09","10-12","13-15",
                "16-18","19-21","22-24","25-27","28-31"
            ],
            default=None
        )

        # ======================
        # CLOSING OTS
        # ======================

        awb["CLOSING_OTS"] = np.select(
            [
                day.between(1,3),
                day.between(4,6),
                day.between(7,9),
                day.between(10,12),
                day.between(13,15),
                day.between(16,18),
                day.between(19,21),
                day.between(22,24),
                day.between(25,27),
                day.between(28,31),
            ],
            [
                26,29,31,3,6,9,12,15,18,31
            ],
            default=None
        )

        return awb
    
    def resolve_col(self, df, options, default=pd.NA):
        """
        Cari nama kolom dari daftar `options` yang ada di df.
        Kalau tidak ketemu → buat kolom baru pakai nama pertama.
        """
        for col in options:
            if col in df.columns:
                return col
        # kalau semua ga ada → buat kolom pertama
        df[options[0]] = default
        return options[0]
    
    def add_aging_carrer(self, df: pd.DataFrame, 
                        holiday_path="//192.168.9.76/d/RYAN/1. References/Holiday.xlsx",
                        debug=False) -> pd.DataFrame:

        df = df.copy()

        # --- Resolve kolom dengan dual name ---
        col_1st_attempt      = self.resolve_col(df, ["1ST_ATTEMPT_DATE"])
        col_aging_1st        = self.resolve_col(df, ["AGING_1ST"])
        col_career_1st       = self.resolve_col(df, ["CAREER_1ST"])
        col_aging_pod        = self.resolve_col(df, ["AGING_POD"])
        col_carrer_pod       = self.resolve_col(df, ["CARRER_POD"])

        # --- Load holiday list ---
        try:
            holidays = pd.read_excel(holiday_path, sheet_name="Holiday", usecols="A")
            holidays = pd.to_datetime(holidays.iloc[:, 0], errors="coerce", dayfirst=True).dropna().dt.normalize()
            holidays = holidays.values.astype("datetime64[D]")
            if debug:
                print(f"[i] Holidays loaded: {len(holidays)} hari libur")
        except Exception as e:
            print(f"[!] Gagal baca holiday file: {e}")
            holidays = np.array([], dtype="datetime64[D]")

        # --- Helper: networkdays ---
        def networkdays(start, end):
            if pd.isna(start) or pd.isna(end):
                return pd.NA
            try:
                start_dt = pd.to_datetime(start, errors="coerce", dayfirst=True)
                end_dt = pd.to_datetime(end, errors="coerce", dayfirst=True)

                if pd.isna(start_dt) or pd.isna(end_dt):
                    return pd.NA

                # NORMALISASI KE TANGGAL SAJA
                start_date = np.datetime64(start_dt.normalize().date(), "D")
                end_date = np.datetime64(end_dt.normalize().date(), "D")

                # SAME DAY → 0 hari kerja
                if end_date <= start_date:
                    return 0

                return np.busday_count(start_date, end_date, holidays=holidays) + 1
            except Exception:
                return pd.NA

        # --- Define mask for Success ---
        mask_success = df["STATUS_POD"].astype(str).str.lower().eq("success")
        mask_non_success = ~mask_success
        etd_numeric = pd.to_numeric(df["ETD"], errors="coerce")

        # --- Clear untuk non-success ---
        for col in [col_1st_attempt, col_aging_1st, col_career_1st, col_aging_pod, col_carrer_pod]:
            if col in df.columns:
                df.loc[mask_non_success, col] = pd.NA

        # --- AGING 1st ATTEMPT ---
        mask_empty = df[col_aging_1st].isna() & mask_success
        df.loc[mask_empty, col_aging_1st] = df[mask_empty].apply(
            lambda row: networkdays(row["TGL_ENTRY"], row[col_1st_attempt]), axis=1
        )

        # --- CAREER 1st ATTEMPT ---
        mask_empty = df[col_career_1st].isna() & mask_success
        aging_1st_numeric = pd.to_numeric(df[col_aging_1st], errors="coerce")
        df.loc[mask_empty, col_career_1st] = np.where(
            (aging_1st_numeric.loc[mask_empty].notna()) & (etd_numeric.loc[mask_empty].notna()),
            np.where(aging_1st_numeric.loc[mask_empty] <= etd_numeric.loc[mask_empty], "Ontime SLA", "Over SLA"),
            pd.NA
        )

        # --- AGING POD ---
        mask_empty = df[col_aging_pod].isna() & mask_success
        df.loc[mask_empty, col_aging_pod] = df[mask_empty].apply(
            lambda row: networkdays(row["TGL_ENTRY"], row["TGL_RECEIVED"]), axis=1
        )

        # --- CARRER POD ---
        mask_empty = df[col_carrer_pod].isna() & mask_success
        aging_pod_numeric = pd.to_numeric(df[col_aging_pod], errors="coerce")
        df.loc[mask_empty, col_carrer_pod] = np.where(
            (aging_pod_numeric.loc[mask_empty].notna()) & (etd_numeric.loc[mask_empty].notna()),
            np.where(aging_pod_numeric.loc[mask_empty] <= etd_numeric.loc[mask_empty], "Ontime SLA", "Over SLA"),
            pd.NA
        )

        return df

    def reorder_columns(self, awb: pd.DataFrame) -> pd.DataFrame:
        """Apply Power Query cleanup, final renames, and column ordering."""
        awb = awb.copy().drop(
            columns=[
                "Posisi 3", "REGION", "Status RT", "Cek Manifest RT",
                "Status_Update", "Status_Update2", "STATUS_POD_UPDATE",
                "DEST RT 2", "Posisi Last Status", "GROUP_OTS.GROUPING_OTS",
                "GROUPING_OTS", "3 LC LS", "Posisi after RT", "Posisi after RT2",
                "Coding Undel", "CUST_ID_2", "USER ID", "AWB - Copy", "DEST_LS",
            ],
            errors="ignore",
        )
        awb = awb.rename(columns={
            "Update Status by RT": "STATUS_POD_UPDATE",
            "Posisi 4": "RESPONCIBILITY",
        })
        wanted_cols_string = "AWB	ID_ACCOUNT	SHIPPER_NAME	TGL_ENTRY	CONSIGNEE_NAME	ADDR1	ADDR2	ADDR3	CONTACT	NOTELP	NOREF	ORIGIN	DEST	SERVICE	QTY	WEIGHT	GOODS_DESCR	INSURANCE_ID	GOODS_VALUE	INSURANCE_VALUE(+)	AMOUNT	INTRUCTION	NOTICE	HOLD_REASON	RECEIVING	RECEIVING_DATE	OUTBOUND_MANIFEST	OUTBOUND_MANIFEST_DATE	INBOUND_MANIFEST	USER_IM	INBOUND_MANIFEST_DATE	MANIFEST_TRANSIT_AGEN	DATE_TRANSIT	HVO_NO	HVO_DATE	HVO_HUB	HVO_HUB_NAME	HVO_HUB_DESTINATION	HVO_HUB_DESTINATION_NAME	HVI_NO	HVI_DATE	RUNSHEET_NO	DATE_RUNSHEET	RUNSHEET_COURIER_ID	RUNSHEET_COURIER_NAME	CODING	STATUS_POD	TGL_RECEIVED	STATUS_LATITUDE	STATUS_LONGITUDE	AGING	ETD	SLA	CARRER	RECEIVED/REASON	TGL_UPDATE_STATUS_POD	WUS_OUTGOING_CODE	WUS_REMARKS	WUS_DATE	INVOICED	AWB_CANCEL	COD_FLAG	BILNOTE_FLAG	BILNOTE_AMOUNT	REFNO_UOB	SCO_NO	WO/DO/PO	NO_INVOICE	PAYMENT_TYPE	DATE_1ST_ATTEMPT	RESULT_1ST_ATTEMPT	LATLONG_1ST_ATTEMPT	DATE_2ND_ATTEMPT	RESULT_2ND_ATTEMPT	LATLONG_2ND_ATTEMPT	DATE_LAST_ATTEMPT	RESULT_LAST_ATTEMPT	LATLONG_LAST_ATTEMPT	PRA_RUNSHEET_NO	PRA_RUNSHEET_NAME	PRA_RUNSHEET_DATE	CS3_DATE	CONNOTE_RETURN_RT	DATE_CONNOTE_RETURN_RT	CONNOTE_RETURN_RF	DATE_CONNOTE_RETURN_RF	USER_CONNOTE	USER_ZONE_CONNOTE	CONFIRM_SHIPMENT_UNDEL	TRANSIT_MANIFEST	TRANSIT_MANIFEST_DATE	TRANSIT_MANIFEST_USER	IREG_MANIFEST	IREG_CODE	IREG_DATE	URL_TTD	URL_FOTO	USER_OM	USER_RECEIVING	AGING_ONGOING	CLAIM_NO	CLAIM_DOC_NO	CLAIM_DATE	NO_CNOTE_FW	ORIGIN_FW	DEST_FW	CODING_STATUS_FW	DESC_STATUS_FW	HBG_NO	HBG_DATE	1ST_HVO_NO	1ST_HVO_DATE	1ST_HVO_USER	LAST_HVO_NO	LAST_HVO_DATE	LAST_HVO_USER	MANIFEST_TRANSIT_SUBAGEN_NO	MANIFEST_TRANSIT_SUBAGEN_DATE	MANIFEST_INBOUND_SUBAGEN_NO	MANIFEST_INBOUND_SUBAGEN_DATE	BAG_NO	LATEST_SM_NO	LATEST_SM_DATE	1ST_PREVIOUS_SM_NO	1ST_PREVIOUS_SM_DATE	2ND_PREVIOUS_SM_NO	2ND_PREVIOUS_SM_DATE	1ST_TRANSIT_MANIFEST_NO	1ST_TRANSIT_MANIFEST_DATE	2ND_TRANSIT_MANIFEST_NO	2ND_TRANSIT_MANIFEST_DATE	3RD_TRANSIT_MANIFEST_NO	3RD_TRANSIT_MANIFEST_DATE	LAST_TRANSIT_MANIFEST_NO	LAST_TRANSIT_MANIFEST_DATE	MTI_USER	MTS_USER	HO_COURIER_NO	HO_COURIER_DATE	WAREHOUSE_DATE	OFFICE_DATE	IRREG_REMAKS	BPIK	ZONE_USER_ENTRI	CORRECT_DESTINATION	CORRECT_SERVICE	CORRECT_AMOUNT	HACB_NO	HACB_DATE	HACB_USER	HBAG_NO	HBAG_DATE	HBAG_USER	PICKUP_DATE	PICKUP_STATUS	PICKUP_COURIER_ID	1ST_RUNSHEET_DATE	1ST_RUNSHEET_COURIERID	URL_CHAT	SINGLE_LEG	LAST_DATE_DO	NO_RCW	DATE_RCW	USER_RCW	DATE_LPR	NO_LPR	NO_RDO	DATE_RDO	NO_DO	PROJECT_KR	HO_OFFICE_NO	HO_OFFICE_DATE	LATEST_SM_ORIGIN	LATEST_SM_DEST	1ST_PREVIOUS_SM_ORIGIN	1ST_PREVIOUS_SM_DEST	2ND_PREVIOUS_SM_ORIGIN	2ND_PREVIOUS_SM_DEST	TGL_TARIK_REPORT	RESPONCIBILITY	STATUS_VERSI_CCC	STATUS_POD_UPDATE	1ST_ATTEMPT_DATE	AGING_1ST	CAREER_1ST	AGING_POD	CARRER_POD	CODING_UNDEL	REASON RETURN	3 LC DEST	NAMA KAB/KOTA 2	REGIONAL	ZONA	GROUPING_SHIPPER	CATEGORY	REFERENCE CUST CCC	PAYMENT_METHODE	CUST_INDUSTRY	BIG_GROUPING_CUST	PIC_NAME_NEW RELATION	PIC SUPPORT DATA	UNIT	DEPT	DATE	PERIODE	PERIODE_WEEK	ORIGIN RT	DEST RT	3LC Last Status	Regional Last Status	Zona Last Status	OTS by CT	PERIODE_OTS	CLOSING_OTS	CODING_RT	RECEIVED/REASON_RT	Return Date"
        wanted_columns = [
            col.strip()
            for col in wanted_cols_string.split('\t')
            if col.strip() != ""
        ]

        missing_columns = [
            column for column in wanted_columns
            if column not in awb.columns
        ]
        if missing_columns:
            raise ValueError(
                "Template output is missing required Power Query columns: "
                + ", ".join(missing_columns)
            )
        return awb.loc[:, wanted_columns]

    def _convert_date_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Convert columns that look like dates to ``datetime64``.

        The output from power query has many ``TGL_*`` and ``*_DATE`` columns
        that are stored as text when pandas writes them back to Excel.  This
        helper ensures they are real datetimes so Excel interprets them
        correctly.
        """
        return normalize_all_dates(df)

    def _save_dataframe(self, df: pd.DataFrame, file_path: str) -> None:
        """Save DataFrame to file based on output_format. Splits into multiple Excel files if too large.

        For Excel output we prefer :mod:`openpyxl` in ``write_only`` mode which
        is significantly faster for large data sets.  If the package is not
        available we fall back to ``xlsxwriter`` so the rest of the code continues
        to work.  The writing logic is shared between the chunking and single
        file paths.
        """
        EXCEL_MAX_ROWS = 1048576

        def _write_openpyxl(dframe: pd.DataFrame, path: str) -> None:
            """Helper that writes ``dframe`` to ``path`` using openpyxl write_only.

            ``openpyxl`` does not understand pandas objects directly so we
            iterate over rows.  The caller is responsible for ensuring the
            directory exists.  In write_only mode the workbook has no active
            worksheet, so we must create one explicitly.
            """
            try:
                import openpyxl
                from openpyxl.cell import WriteOnlyCell
            except ImportError:  # pragma: no cover - defensive
                raise

            # Tentukan format tanggal SEBELUM astype(object), karena konversi
            # itu menghapus dtype datetime64 dan kolomnya jadi tidak terdeteksi.
            # Tanpa number_format eksplisit openpyxl memakai
            # 'yyyy-mm-dd h:mm:ss', jadi kolom DATE ikut menampilkan jam.
            date_col_idx = {
                i: excel_date_format(col)
                for i, col in enumerate(dframe.columns)
                if pd.api.types.is_datetime64_any_dtype(dframe[col])
            }

            dframe = dframe.astype(object).where(pd.notna(dframe), None)

            # Teks berawalan '=' (mis. nama shipper '= I2Y STORE =') ditulis
            # openpyxl sebagai rumus. Rumusnya tidak sah, dan Excel menolak
            # membuka file tanpa recovery — jadi sel-nya dipaksa jadi teks.
            formula_pos = find_formula_cells(dframe)

            wb = openpyxl.Workbook(write_only=True)
            # ``write_only`` workbooks don't initialise an ``active`` sheet; create
            # one explicitly and give it a name if you care (defaults to
            # "Sheet").
            ws = wb.create_sheet()
            # header row
            ws.append(list(dframe.columns))

            for row_pos, row in enumerate(dframe.itertuples(index=False)):
                row_data = list(row)

                for i, fmt in date_col_idx.items():
                    val = row_data[i]
                    if isinstance(val, datetime):
                        cell = WriteOnlyCell(ws, value=val)
                        cell.number_format = fmt
                        row_data[i] = cell

                for i in formula_pos.get(row_pos, ()):
                    row_data[i] = text_cell(ws, row_data[i])

                ws.append(row_data)

            wb.save(path)

        # choose writer function depending on availability
        use_openpyxl = False
        try:
            import openpyxl  # noqa: F401
            use_openpyxl = True
        except ImportError:
            use_openpyxl = False

        if self.output_format == 'csv':
            df.to_csv(file_path, index=False)
            return

        # excel branch
        def _write_chunk(chunk_df: pd.DataFrame, dest: str) -> None:
            if use_openpyxl:
                _write_openpyxl(chunk_df, dest)
            else:
                # Fallback tanpa openpyxl: xlsxwriter hanya bisa satu format
                # untuk semua kolom, jadi dipakai format tanggal+jam.
                with pd.ExcelWriter(dest, engine='xlsxwriter',
                                    datetime_format=DEFAULT_DATETIME_FORMAT,
                                    date_format=DATE_NUMBER_FORMATS['DATE']) as writer:
                    chunk_df.to_excel(writer, index=False)

        if len(df) > EXCEL_MAX_ROWS:
            num_files = (len(df) // EXCEL_MAX_ROWS) + (1 if len(df) % EXCEL_MAX_ROWS else 0)
            for i in range(num_files):
                start_row = i * EXCEL_MAX_ROWS
                end_row = min((i + 1) * EXCEL_MAX_ROWS, len(df))
                chunk = df.iloc[start_row:end_row]
                base, ext = os.path.splitext(file_path)
                chunk_file = f"{base}_part{i+1}{ext}"
                _write_chunk(chunk, chunk_file)
        else:
            _write_chunk(df, file_path)

    def _save_output(self, awb: pd.DataFrame):

        saver = TemplateSaver()

        # tentukan base directory
        if self.base_dir:
            base_dir = self.base_dir
        elif self.output_file:
            base_dir = self.output_file
        else:
            base_dir = os.getcwd()

        os.makedirs(base_dir, exist_ok=True)

        if self.split_by_status:

            print("Saving with TemplateSaver (split OPEN/CLOSE) ->", base_dir)

            saver.save(awb, base_dir)

        else:

            file_path = os.path.join(base_dir, "RESULT.xlsx")

            print("Saving to:", file_path)

            self._save_dataframe(awb, file_path)

    def process(self, source_df: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        """Main processing function."""
        start = time.time()

        awb = self.df_awb.copy()
        rt = self.df_rt.copy()
        shipper_group, coding_undel, tabel_zona, pod_cod_ccc, user_entry, posisi = self.load_references()

        awb = self.process_awb(awb, tabel_zona, coding_undel, shipper_group, user_entry, pod_cod_ccc)
        awb = self.revise_status_pod_non_rt(awb)
        awb = self.merge_rt(awb, rt, posisi, tabel_zona)
        awb = self.add_final_columns(awb)
        awb = self.add_aging_carrer(awb)

        awb = self.reorder_columns(awb)

        # Convert any date-like columns to datetime so Excel will recognize them
        awb = self._convert_date_columns(awb)
        awb = self.convert_power_query_numeric_columns(awb)

        # Handle output splitting
        self._save_output(awb)

        return awb

# Example usage:
# processor = TemplateProcessor(
#     df_awb=awb_df,
#     df_rt=rt_df,
#     ref_file="path/to/reference.xlsx",
#     output_file="path/to/RESULT.xlsx",
#     split_by_status=True,
#     split_by_periode=True,
#     output_format='csv'  # Use 'csv' for faster splitting, 'excel' for Excel format
# )
# result_df = processor.process(source_df=your_source_dataframe)
