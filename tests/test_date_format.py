"""Format tanggal Excel harus eksplisit di SEMUA jalur tulis.

Tanpa number_format, openpyxl memberi default 'yyyy-mm-dd h:mm:ss' sehingga
kolom DATE ikut menampilkan jam 00:00:00 dan harus dirapikan manual.
"""

import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from template_saver import TemplateSaver, excel_date_format  # noqa: E402
from process_template import TemplateProcessor  # noqa: E402


@pytest.fixture
def df():
    return pd.DataFrame({
        "AWB": ["123", "456"],
        "DATE": pd.to_datetime(["2026-08-18", "2026-08-19"]),
        "TGL_ENTRY": pd.to_datetime(["2026-08-18 14:08", "2026-08-19 09:30"]),
        "RECEIVING_DATE": pd.to_datetime(["2026-08-18 07:15", "2026-08-19 08:00"]),
        "PICKUP_DATE": pd.to_datetime(["2026-08-17 10:00", None]),
        "TEKS": ["a", "b"],
    })


def baca_format(path):
    wb = openpyxl.load_workbook(path)
    ws = wb.active
    header = [c.value for c in ws[1]]
    hasil = {header[c.column - 1]: c.number_format for c in ws[2]}
    wb.close()
    return hasil


def test_format_kolom_tanggal():
    # DATE tanpa jam, kolom waktu kejadian dengan jam
    assert excel_date_format("DATE") == "m/d/yyyy"
    assert excel_date_format("TGL_ENTRY") == "m/d/yy h:mm"
    # kolom datetime lain tetap dapat format eksplisit, bukan default openpyxl
    assert excel_date_format("RECEIVING_DATE") == "m/d/yy h:mm"


def test_template_saver_menulis_format_tanggal(df, tmp_path):
    path = tmp_path / "saver.xlsx"
    TemplateSaver()._write_single_excel(df, str(path))

    fmt = baca_format(path)
    assert fmt["DATE"] == "m/d/yyyy"
    assert fmt["TGL_ENTRY"] == "m/d/yy h:mm"
    assert fmt["RECEIVING_DATE"] == "m/d/yy h:mm"


def test_jalur_open_load_harian_menulis_format_tanggal(df, tmp_path):
    # split_by_status=False -> lewat TemplateProcessor._save_dataframe
    proc = TemplateProcessor.__new__(TemplateProcessor)
    proc.output_format = "excel"

    path = tmp_path / "open_load.xlsx"
    proc._save_dataframe(df, str(path))

    fmt = baca_format(path)
    assert fmt["DATE"] == "m/d/yyyy", "kolom DATE tidak boleh menampilkan jam"
    assert fmt["TGL_ENTRY"] == "m/d/yy h:mm"
    assert fmt["RECEIVING_DATE"] == "m/d/yy h:mm"


def test_dua_jalur_tulis_menghasilkan_format_sama(df, tmp_path):
    a = tmp_path / "a.xlsx"
    b = tmp_path / "b.xlsx"

    TemplateSaver()._write_single_excel(df, str(a))

    proc = TemplateProcessor.__new__(TemplateProcessor)
    proc.output_format = "excel"
    proc._save_dataframe(df, str(b))

    assert baca_format(a) == baca_format(b)


def test_nilai_kosong_tidak_merusak_penulisan(df, tmp_path):
    path = tmp_path / "kosong.xlsx"
    proc = TemplateProcessor.__new__(TemplateProcessor)
    proc.output_format = "excel"
    proc._save_dataframe(df, str(path))

    wb = openpyxl.load_workbook(path)
    ws = wb.active
    header = [c.value for c in ws[1]]
    kolom = header.index("PICKUP_DATE") + 1
    assert ws.cell(row=3, column=kolom).value is None
    wb.close()
