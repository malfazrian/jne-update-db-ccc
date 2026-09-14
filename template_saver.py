import os
import re
import pandas as pd
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from datetime import datetime
from parse_dates import normalize_all_dates

EXCEL_MAX_ROWS = 1048576
EXCEL_MAX_DATA_ROWS = EXCEL_MAX_ROWS - 1

# Format tampilan tanggal di Excel.
#
# WAJIB diisi untuk SETIAP kolom datetime: kalau number_format dibiarkan
# kosong, openpyxl memberi default 'yyyy-mm-dd h:mm:ss' sehingga kolom yang
# semestinya tanggal saja ikut menampilkan jam 00:00:00.
DATE_NUMBER_FORMATS = {
    "TGL_ENTRY": "m/d/yy h:mm",
    "DATE": "m/d/yyyy",
}

# Dipakai kolom datetime yang tidak disebut di atas (kolom jam kejadian).
DEFAULT_DATETIME_FORMAT = "m/d/yy h:mm"


def excel_date_format(column_name) -> str:
    """Format Excel untuk satu kolom datetime."""
    return DATE_NUMBER_FORMATS.get(column_name, DEFAULT_DATETIME_FORMAT)


def find_formula_cells(df) -> dict:
    """{posisi_baris: [posisi_kolom, ...]} untuk sel teks yang diawali '='.

    openpyxl menganggap string berawalan '=' sebagai RUMUS dan menulisnya
    sebagai <f>...</f>.  Isi seperti nama shipper '= I2Y STORE =' jadi rumus
    tidak sah, dan Excel menolak membuka file-nya tanpa proses recovery.
    """
    positions = {}

    for i in range(df.shape[1]):
        kolom = df.iloc[:, i]
        if kolom.dtype != object:
            continue

        mask = kolom.map(lambda x: isinstance(x, str) and x.startswith("=")).to_numpy()
        if not mask.any():
            continue

        for row_pos in mask.nonzero()[0]:
            positions.setdefault(int(row_pos), []).append(i)

    return positions


def text_cell(ws, value):
    """Sel yang dipaksa bertipe teks, supaya isinya tidak dibaca sebagai rumus."""
    cell = WriteOnlyCell(ws, value=value)
    cell.data_type = "s"
    return cell


def fix_formula_cells_in_sheet(ws, df, first_row: int = 2, first_col: int = 1):
    """Perbaiki sel rumus palsu di worksheet biasa (bukan write_only).

    Dipakai untuk jalur ``DataFrame.to_excel``: pandas menaruh nilainya lewat
    openpyxl, jadi teks berawalan '=' ikut jadi rumus di sana.  Baris/kolom
    dihitung dari posisi sel data pertama.
    """
    for row_pos, cols in find_formula_cells(df).items():
        for col_pos in cols:
            cell = ws.cell(row=first_row + row_pos, column=first_col + col_pos)
            if isinstance(cell.value, str):
                cell.data_type = "s"


def save_excel_without_formulas(df, path, **kwargs):
    """``df.to_excel`` yang aman: teks berawalan '=' tetap ditulis sebagai teks."""
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, **kwargs)
        fix_formula_cells_in_sheet(writer.book.active, df)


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

        # Format Excel untuk tiap kolom datetime. Semua kolom datetime harus
        # dapat format eksplisit, kalau tidak openpyxl memakai
        # 'yyyy-mm-dd h:mm:ss' dan kolom tanggal ikut menampilkan jam.
        date_col_idx = {}  # {column_position: format_string}

        for i, col in enumerate(columns):
            if pd.api.types.is_datetime64_any_dtype(df[col]):
                date_col_idx[i] = excel_date_format(col)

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

        # Sel teks berawalan '=' harus dipaksa jadi teks; kalau tidak Excel
        # menganggapnya rumus rusak dan meminta recovery saat file dibuka.
        formula_pos = find_formula_cells(df)

        for row_pos, row_data in enumerate(data):
            for idx, fmt in date_col_idx.items():
                val = row_data[idx]
                if isinstance(val, datetime):
                    cell = _WOC(ws, value=val)
                    cell.number_format = fmt
                    row_data[idx] = cell

            for idx in formula_pos.get(row_pos, ()):
                row_data[idx] = text_cell(ws, row_data[idx])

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

        # Preserve all invalid rows separately, even when AWB is populated or
        # duplicates a valid row. They must never become OPEN/CLOSE output.
        invalid_mask = awb["STATUS_POD_UPDATE"].astype("string").str.strip().eq("Invalid AWB").fillna(False)
        blank_df = awb.loc[invalid_mask].copy()
        if not blank_df.empty:
            blank_dir = os.path.join(base_dir, "BLANK")
            os.makedirs(blank_dir, exist_ok=True)
            blank_path = os.path.join(blank_dir, "BLANK.xlsx")
            print(f"Saving {len(blank_df):,} Invalid AWB rows -> {blank_dir}")
            self.write_new_excel(blank_df, blank_path)
        awb = awb.loc[~invalid_mask].copy()
        if awb.empty:
            return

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
