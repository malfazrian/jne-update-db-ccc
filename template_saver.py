import os
import re
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell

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

SOURCE_ROW_CHUNK = 10_000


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


def source_is_path(source) -> bool:
    return isinstance(source, (str, os.PathLike))


def _awb_column_index(headers) -> int:
    lowered = [
        str(header).lower().strip() if header is not None else ""
        for header in headers
    ]
    try:
        return lowered.index("awb")
    except ValueError:
        raise KeyError("AWB")


def _row_values(row, width):
    values = list(row[:width]) if row is not None else []
    if len(values) < width:
        values.extend([None] * (width - len(values)))
    return values


@contextmanager
def _iter_xlsx_rows(path):
    workbook = load_workbook(
        path, read_only=True, data_only=True, keep_links=False
    )
    try:
        sheet = workbook.worksheets[0]
        if hasattr(sheet, "reset_dimensions"):
            sheet.reset_dimensions()
        rows = sheet.iter_rows(values_only=True)
        try:
            header = next(rows)
        except StopIteration as exc:
            raise ValueError(f"Empty workbook: {path}") from exc
        headers = ["" if cell is None else str(cell) for cell in header]
        yield headers, rows
    finally:
        workbook.close()


def load_source_awb_set(path, normalize) -> set:
    """AWB values only. Does not materialize the rest of the workbook."""
    path = Path(path)
    print(f"Reading source AWB only: {path}")
    if path.suffix.lower() == ".csv":
        sample = pd.read_csv(path, nrows=0)
        column = sample.columns[_awb_column_index(sample.columns)]
        series = pd.read_csv(path, usecols=[column], dtype=str)[column]
        return {awb for awb in (normalize(value) for value in series.dropna()) if awb}

    awbs = set()
    with _iter_xlsx_rows(path) as (headers, rows):
        awb_idx = _awb_column_index(headers)
        for row in rows:
            if row is None or awb_idx >= len(row):
                continue
            awb = normalize(row[awb_idx])
            if awb:
                awbs.add(awb)
    return awbs


def load_source_rows_for_awbs(path, missing_awbs, normalize) -> pd.DataFrame:
    """Full source rows for the given AWB set, streamed in bounded chunks."""
    path = Path(path)
    missing_awbs = set(missing_awbs)
    if not missing_awbs:
        return pd.DataFrame()

    print(f"Loading {len(missing_awbs)} missing AWB row(s) from source (streaming)")
    if path.suffix.lower() == ".csv":
        parts = []
        for chunk in pd.read_csv(path, dtype=str, chunksize=SOURCE_ROW_CHUNK):
            column = chunk.columns[_awb_column_index(chunk.columns)]
            matched = chunk.loc[chunk[column].map(normalize).isin(missing_awbs)]
            if not matched.empty:
                parts.append(matched)
        if not parts:
            return pd.DataFrame()
        return pd.concat(parts, ignore_index=True)

    records = []
    with _iter_xlsx_rows(path) as (headers, rows):
        width = len(headers)
        awb_idx = _awb_column_index(headers)
        for row in rows:
            values = _row_values(row, width)
            awb = normalize(values[awb_idx])
            if awb in missing_awbs:
                records.append(values)
    return pd.DataFrame(records, columns=headers)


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

        keys = cls.normalize_awb_series(df["AWB"])
        if status_column and status_column in df.columns:
            ranked = pd.DataFrame({
                "key": keys,
                "close": df[status_column].isin(cls.CLOSE_STATUSES).astype("int8"),
                "order": range(len(df)),
            })
            ranked = ranked.sort_values(
                ["close", "order"],
                ascending=[False, True],
                kind="mergesort",
            )
            duplicate = ranked["key"].ne("") & ranked["key"].duplicated(keep="first")
            keep = pd.Series(True, index=df.index)
            keep.loc[ranked.index[duplicate]] = False
        else:
            keep = ~(keys.ne("") & keys.duplicated(keep="first"))

        removed_count = int((~keep).sum())
        if removed_count == 0:
            return df, 0
        return df.loc[keep], removed_count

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
        """Write OPEN *_RECOVERY.xlsx for AWBs present in source but not output.

        ``source_df`` may be a DataFrame (tests) or a path to the original
        xlsx/csv. Paths stream the AWB column first so a million-row source
        is not loaded as a full object array.
        """
        ext = ".xlsx"

        month_code = self.get_month_code(output_df, base_dir)

        output_df["AWB"] = self.normalize_awb_series(output_df["AWB"])
        output_awb = {awb for awb in output_df["AWB"].dropna() if awb}

        if source_is_path(source_df):
            source_path = Path(source_df)
            input_awb = load_source_awb_set(source_path, self.normalize_awb_value)
        else:
            source_df["AWB"] = self.normalize_awb_series(source_df["AWB"])
            input_awb = {awb for awb in source_df["AWB"].dropna() if awb}

        print(f"Input AWB count: {len(input_awb)}")
        print(f"Output AWB count: {len(output_awb)}")

        missing_awb = input_awb - output_awb

        if not missing_awb:
            print("No missing AWB detected")
            return

        print(f"WARNING: {len(missing_awb)} AWB missing from output")

        if source_is_path(source_df):
            missing_rows = load_source_rows_for_awbs(
                Path(source_df), missing_awb, self.normalize_awb_value
            )
            if missing_rows.empty:
                print("No missing AWB rows found in source after scan")
                return
            awb_col = missing_rows.columns[_awb_column_index(missing_rows.columns)]
            missing_rows[awb_col] = self.normalize_awb_series(missing_rows[awb_col])
        else:
            missing_rows = source_df[source_df["AWB"].isin(missing_awb)].copy()

        missing_rows = normalize_all_dates(missing_rows)

        recovery_path = os.path.join(
            base_dir,
            f"OPEN {month_code}_RECOVERY{ext}"
        )

        recovery_path = self._get_unique_path(recovery_path)

        print("Saving missing AWB ->", recovery_path)

        self.write_new_excel(missing_rows, recovery_path)
