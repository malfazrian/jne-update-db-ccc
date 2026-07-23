import os
import re
import pandas as pd
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from datetime import datetime
from parse_dates import normalize_all_dates

EXCEL_MAX_ROWS = 1048576
EXCEL_MAX_DATA_ROWS = EXCEL_MAX_ROWS - 1


class TemplateSaver:
    CLOSE_STATUSES = {'Success', 'Return Shipper'}

    @staticmethod
    def normalize_awb_value(value):
        if pd.isna(value):
            return ""

        text = str(value).strip()

        while text.startswith("'"):
            text = text[1:].strip()

        if text.endswith(".0") and text[:-2].isdigit():
            text = text[:-2]

        return text

    @classmethod
    def normalize_awb_series(cls, series):
        return series.map(cls.normalize_awb_value)

    @classmethod
    def deduplicate_awb(cls, df, status_column=None):
        if df.empty or "AWB" not in df.columns:
            return df.copy(), 0

        work = df.copy()
        work["_AWB_DEDUP_KEY"] = cls.normalize_awb_series(work["AWB"])
        work["_AWB_ORIGINAL_ORDER"] = range(len(work))

        if status_column and status_column in work.columns:
            work["_AWB_CLOSE_PRIORITY"] = work[status_column].isin(cls.CLOSE_STATUSES).astype(int)
            work = work.sort_values(
                ["_AWB_CLOSE_PRIORITY", "_AWB_ORIGINAL_ORDER"],
                ascending=[False, True],
                kind="mergesort",
            )

        duplicate_mask = (
            work["_AWB_DEDUP_KEY"].ne("")
            & work["_AWB_DEDUP_KEY"].duplicated(keep="first")
        )
        removed_count = int(duplicate_mask.sum())

        work = work.loc[~duplicate_mask].sort_values("_AWB_ORIGINAL_ORDER", kind="mergesort")

        helper_cols = [
            "_AWB_DEDUP_KEY",
            "_AWB_ORIGINAL_ORDER",
            "_AWB_CLOSE_PRIORITY",
        ]
        work = work.drop(columns=[col for col in helper_cols if col in work.columns])

        return work, removed_count

    def get_next_open_filename(self, base_dir, month_code, ext):

        base_name = f"OPEN {month_code}"
        base_path = os.path.join(base_dir, f"{base_name}{ext}")

        if not os.path.exists(base_path):
            return base_path

        i = 1

        while True:

            new_path = os.path.join(base_dir, f"{base_name} {i}{ext}")

            if not os.path.exists(new_path):
                return new_path

            i += 1

    def get_next_close_filename(self, base_dir, ext):

        max_num = 0

        for f in os.listdir(base_dir):
            m = re.match(rf"CLOSE (\d+){ext}", f)
            if m:
                max_num = max(max_num, int(m.group(1)))

        next_num = max_num + 1
        return os.path.join(base_dir, f"CLOSE {next_num}{ext}")


    def get_month_code(self, awb, base_dir):

        month_map = {
            "JANUARI": "JAN",
            "FEBRUARI": "FEB",
            "MARET": "MAR",
            "APRIL": "APR",
            "MEI": "MEI",
            "JUNI": "JUN",
            "JULI": "JUL",
            "AGUSTUS": "AUG",
            "SEPTEMBER": "SEP",
            "OKTOBER": "OKT",
            "NOVEMBER": "NOV",
            "DESEMBER": "DES",
        }

        # 1️⃣ Try from folder name
        try:
            folder_name = os.path.basename(base_dir).upper()

            for indo, eng in month_map.items():
                if indo in folder_name:
                    return eng
        except:
            pass

        # 2️⃣ Fallback from TGL_ENTRY
        try:
            tgl = pd.to_datetime(awb['TGL_ENTRY'], errors='coerce').dropna().iloc[0]
            return tgl.strftime("%b").upper()
        except:
            return "UNK"
        
    def _format_row(self, row, columns):

        formatted = []

        for col, val in zip(columns, row):

            if val is None:
                formatted.append(None)
                continue

            if isinstance(val, pd.Timestamp):
                val = val.to_pydatetime()

            formatted.append(val)

        return formatted
    
    def _get_unique_path(self, path):

        if not os.path.exists(path):
            return path

        base, ext = os.path.splitext(path)

        i = 1

        while True:

            new_path = f"{base} {i}{ext}"

            if not os.path.exists(new_path):
                return new_path

            i += 1

    def _write_single_excel(self, df, path):
        """Fast single-chunk writer. `path` must already be collision-free;
        `df` must fit in one Excel sheet (<= EXCEL_MAX_DATA_ROWS rows).

        Speed improvements over the old write_new_excel:
        - Datetime columns converted in bulk (vectorized) instead of per-row
        - Formula-escape applied with pandas str operations, not a Python loop
        - NA/NaN/NaT replaced with None in one vectorized pass
        - df.values.tolist() materialises all data in one C-level call
        - WriteOnlyCell objects created only for actual datetime cells that
          need a number_format; everything else is a plain Python value
        """
        df = df.copy()
        columns = list(df.columns)

        # Columns that need a specific Excel number_format
        date_fmt_map = {"TGL_ENTRY": "m/d/yy h:mm", "DATE": "m/d/yyyy"}
        date_col_idx = {}  # {column_position: format_string}

        # Bulk-convert datetime64 columns to Python datetime objects
        for i, col in enumerate(columns):
            if pd.api.types.is_datetime64_any_dtype(df[col]):
                if col in date_fmt_map:
                    date_col_idx[i] = date_fmt_map[col]

        # Object columns can be mixed-type; only inspect real strings.
        for col in df.select_dtypes(include=["object"]).columns:
            mask = df[col].apply(lambda x: isinstance(x, str) and x.startswith("="))
            if mask.any():
                df.loc[mask, col] = "'" + df.loc[mask, col].astype(str)

        # Replace ALL NA / NaN / NaT with None in one pass
        df = df.astype(object).where(pd.notna(df), None)

        # Ensure AWB column values are exported with a leading single-quote
        if "AWB" in df.columns:
            def _ensure_quote(x):
                if x is None:
                    return None
                s = str(x)
                if s.startswith("'"):
                    return s
                return "'" + s

            df["AWB"] = df["AWB"].apply(_ensure_quote)
        # Materialise to nested Python lists in one C-level call
        # (much faster than itertuples for large DataFrames)
        data = df.values.tolist()

        wb = Workbook(write_only=True)
        ws = wb.create_sheet()
        ws.append(columns)

        _WOC = WriteOnlyCell  # local ref avoids repeated global lookup in tight loop

        if date_col_idx:
            for row_data in data:
                for idx, fmt in date_col_idx.items():
                    val = row_data[idx]
                    if isinstance(val, datetime):
                        cell = _WOC(ws, value=val)
                        cell.number_format = fmt
                        row_data[idx] = cell
                ws.append(row_data)
        else:
            for row_data in data:
                ws.append(row_data)

        wb.save(str(path))

    def write_new_excel(self, df, path):
        """Write DataFrame to Excel, auto-splitting into numbered parts when
        the row count exceeds Excel's per-sheet limit."""
        if len(df) > EXCEL_MAX_DATA_ROWS:
            base, ext = os.path.splitext(str(path))
            remaining = df
            part = 1
            while not remaining.empty:
                chunk = remaining.iloc[:EXCEL_MAX_DATA_ROWS]
                chunk_path = (
                    self._get_unique_path(path)
                    if part == 1
                    else self._get_unique_path(f"{base}_part{part}{ext}")
                )
                print(f"  Writing part {part} ({len(chunk):,} rows) -> {os.path.basename(str(chunk_path))}")
                self._write_single_excel(chunk, chunk_path)
                remaining = remaining.iloc[EXCEL_MAX_DATA_ROWS:]
                part += 1
        else:
            self._write_single_excel(df, self._get_unique_path(path))

    def save(self, awb, base_dir):

        awb, removed_count = self.deduplicate_awb(awb, status_column="STATUS_POD_UPDATE")

        if removed_count:
            print(f"Removed {removed_count} duplicate AWB row(s) before OPEN/CLOSE split")

        close_mask = awb['STATUS_POD_UPDATE'].isin(self.CLOSE_STATUSES)

        close_df, close_removed = self.deduplicate_awb(awb[close_mask])
        open_df, open_removed = self.deduplicate_awb(awb[~close_mask])

        close_keys = {
            key
            for key in self.normalize_awb_series(close_df["AWB"]).dropna()
            if key
        }

        if close_keys and not open_df.empty:
            open_keys = self.normalize_awb_series(open_df["AWB"])
            before_open = len(open_df)
            open_df = open_df.loc[~open_keys.isin(close_keys)].copy()
            open_removed += before_open - len(open_df)

        if close_removed:
            print(f"Removed {close_removed} duplicate AWB row(s) from CLOSE output")

        if open_removed:
            print(f"Removed {open_removed} duplicate AWB row(s) from OPEN output")

        ext = ".xlsx"

        month_code = self.get_month_code(awb, base_dir)

        # CLOSE FILE
        if not close_df.empty:

            close_path = self.get_next_close_filename(base_dir, ext)

            print("Saving CLOSE ->", close_path)

            self.write_new_excel(close_df, close_path)

        # OPEN FILE
        if not open_df.empty:
            remaining_df = open_df

            while not remaining_df.empty:

                open_path = self.get_next_open_filename(base_dir, month_code, ext)
                chunk_df = remaining_df.iloc[:EXCEL_MAX_DATA_ROWS]

                print("Creating OPEN ->", open_path)
                
                self._write_single_excel(chunk_df, open_path)

                remaining_df = remaining_df.iloc[EXCEL_MAX_DATA_ROWS:]

    def recover_missing_awb(self, source_df, output_df, base_dir):

        ext = ".xlsx"

        month_code = self.get_month_code(output_df, base_dir)

        # pastikan AWB string bersih
        source_df["AWB"] = self.normalize_awb_series(source_df["AWB"])
        output_df["AWB"] = self.normalize_awb_series(output_df["AWB"])

        input_awb = {awb for awb in source_df["AWB"].dropna() if awb}
        output_awb = {awb for awb in output_df["AWB"].dropna() if awb}

        print(f"Input AWB count: {len(input_awb)}")
        print(f"Output AWB count: {len(output_awb)}")

        missing_awb = input_awb - output_awb

        if not missing_awb:
            print("No missing AWB detected")
            return

        print(f"WARNING: {len(missing_awb)} AWB missing from output")

        # ambil seluruh kolom dari source
        missing_rows = source_df[source_df["AWB"].isin(missing_awb)].copy()

        # =========================
        # FIX DATE COLUMN TYPES
        # =========================
        missing_rows = normalize_all_dates(missing_rows)

        # =========================

        recovery_path = os.path.join(
            base_dir,
            f"OPEN {month_code}_RECOVERY{ext}"
        )

        recovery_path = self._get_unique_path(recovery_path)

        print("Saving missing AWB ->", recovery_path)

        self.write_new_excel(missing_rows, recovery_path)
