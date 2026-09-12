"""File Excel hasil bot harus bisa dibuka tanpa recovery, dan tanggalnya benar.

Dua kerusakan nyata pada OPEN LOAD 210826.xlsx:
  1. Nama shipper '= I2Y STORE =' ditulis openpyxl sebagai rumus <f>, membuat
     Excel menolak file dan meminta recovery.
  2. TGL_ENTRY '21-aug-2026 17:11' terbaca sebagai 21 NOVEMBER, karena pandas
     menebak format '%d-aug-%Y %H:%m' (menit dibaca sebagai bulan).
"""

import sys
import zipfile
from pathlib import Path

import openpyxl
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from parse_dates import try_parse_column  # noqa: E402
from process_template import TemplateProcessor  # noqa: E402
from template_saver import TemplateSaver  # noqa: E402


NAMA_MIRIP_RUMUS = "= I2Y STORE ="


def df_rumus():
    return pd.DataFrame({
        "AWB": ["'CM1", "'CM2"],
        "SHIPPER_NAME": [NAMA_MIRIP_RUMUS, "Toko Biasa"],
        "TGL_ENTRY": pd.to_datetime(["2026-08-21 17:11", "2026-08-21 09:30"]),
    })


def cek_file_teks_bukan_rumus(path):
    isi = zipfile.ZipFile(path).read("xl/worksheets/sheet1.xml").decode()
    assert "<f>" not in isi, "masih ada sel rumus — Excel akan minta recovery"

    wb = openpyxl.load_workbook(path)
    nilai = [c.value for c in wb.active["B"]]
    wb.close()
    assert NAMA_MIRIP_RUMUS in nilai


def test_template_saver_menulis_teks_berawalan_sama_dengan_sebagai_teks(tmp_path):
    path = tmp_path / "saver.xlsx"
    TemplateSaver()._write_single_excel(df_rumus(), str(path))
    cek_file_teks_bukan_rumus(path)


def test_open_load_menulis_teks_berawalan_sama_dengan_sebagai_teks(tmp_path):
    proc = TemplateProcessor.__new__(TemplateProcessor)
    proc.output_format = "excel"
    path = tmp_path / "open_load.xlsx"
    proc._save_dataframe(df_rumus(), str(path))
    cek_file_teks_bukan_rumus(path)


def test_tgl_entry_format_apex_tidak_pindah_bulan():
    # menit 01-12 adalah yang dulu tertukar jadi bulan
    nilai = [f"21-aug-2026 17:{menit:02d}" for menit in range(0, 60)]
    parsed, _ = try_parse_column(pd.Series(nilai), "TGL_ENTRY")

    assert parsed.isna().sum() == 0
    assert set(parsed.dt.month) == {8}
    assert set(parsed.dt.day) == {21}
    assert list(parsed.dt.minute) == list(range(0, 60))


def test_format_lain_masih_terbaca():
    parsed, _ = try_parse_column(
        pd.Series(["08/21/2026 17:11", "12/31/2026 00:05"]), "DATE"
    )
    assert parsed.isna().sum() == 0
    assert list(parsed.dt.month) == [8, 12]
    assert list(parsed.dt.minute) == [11, 5]


def test_to_excel_biasa_tidak_menulis_rumus(tmp_path):
    from template_saver import save_excel_without_formulas

    path = tmp_path / "polos.xlsx"
    save_excel_without_formulas(df_rumus(), path)
    cek_file_teks_bukan_rumus(path)


def test_perbaikan_sel_rumus_pada_sheet_dengan_offset(tmp_path):
    import pandas as pd
    from template_saver import fix_formula_cells_in_sheet

    df = df_rumus()
    path = tmp_path / "offset.xlsx"

    # tiru jalur merge: 2 baris meta dulu, data mulai baris ke-3
    meta = pd.DataFrame([["judul", "", ""], ["", "", ""]])
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        meta.to_excel(writer, index=False, header=False)
        df.to_excel(writer, index=False, header=False, startrow=2)
        fix_formula_cells_in_sheet(writer.book.active, df, first_row=3)

    isi = zipfile.ZipFile(path).read("xl/worksheets/sheet1.xml").decode()
    assert "<f>" not in isi

    wb = openpyxl.load_workbook(path)
    assert wb.active.cell(row=3, column=2).value == NAMA_MIRIP_RUMUS
    wb.close()
