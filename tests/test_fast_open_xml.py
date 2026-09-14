from datetime import datetime
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from fast_open_xml import eligible, merge


def source(path, rows):
    book = Workbook()
    sheet = book.active
    sheet.append(["AWB", "TEXT", "DATE"])
    sheet.column_dimensions["B"].width = 31
    for row in rows:
        sheet.append(row)
        sheet.cell(sheet.max_row, 3).number_format = "dd/mm/yyyy"
        sheet.cell(sheet.max_row, 1).font = Font(bold=True)
        if isinstance(row[1], str) and row[1].startswith("="):
            sheet.cell(sheet.max_row, 2).data_type = "s"
    book.save(path)


def test_payload_and_coordinates_remain_correct_across_files_and_parts(tmp_path):
    first, second = tmp_path / "first.xlsx", tmp_path / "second.xlsx"
    rows = [["'001", 'literal r="A2" and r="3"', datetime(2026, 9, 14)],
            ["'002", '=literal <c r="A2"> & text', None],
            ["'003", '"quotes" and Unicode 日本語', datetime(2026, 9, 15)],
            ["'004", None, None]]
    source(first, rows[:2])
    source(second, rows[2:])
    assert eligible([first, second])[0]
    outputs, total = merge([first, second], tmp_path / "out", "OPEN SEP", limit=3)
    assert total == 4
    assert [p.name for p in outputs] == ["OPEN SEP.xlsx", "OPEN SEP 2.xlsx"]
    values = []
    for output in outputs:
        book = load_workbook(output)
        sheet = book.active
        values.extend([list(row) for row in sheet.iter_rows(min_row=2, values_only=True)])
        assert sheet["A2"].font.bold
        assert sheet["C2"].number_format == "dd/mm/yyyy"
        assert sheet.column_dimensions["B"].width == 31
        book.close()
        with ZipFile(output) as archive:
            assert archive.testzip() is None
    assert values == rows


def test_row_spanning_read_buffers(monkeypatch, tmp_path):
    monkeypatch.setattr("fast_open_xml.BLOCK", 1024)
    original = tmp_path / "source.xlsx"
    source(original, [["1", "x" * 20000, None], ["2", "tail", None]])
    outputs, total = merge([original], tmp_path / "out", "OPEN SEP")
    book = load_workbook(outputs[0])
    assert total == 2
    assert book.active["B2"].value == "x" * 20000
    assert book.active["B3"].value == "tail"
    book.close()


def test_sparse_rows_and_row_height_preserved(tmp_path):
    path = tmp_path / "source.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.append(["AWB"])
    sheet["A4"] = "four"
    sheet.row_dimensions[4].height = 32
    book.save(path)
    outputs, total = merge([path], tmp_path / "out", "OPEN SEP")
    book = load_workbook(outputs[0])
    assert total == 3
    assert book.active["A4"].value == "four"
    assert book.active.row_dimensions[4].height == 32
    book.close()


def test_different_style_tables_decline_fast_path(tmp_path):
    first, second = tmp_path / "first.xlsx", tmp_path / "second.xlsx"
    source(first, [["1", "a", None]])
    source(second, [["2", "b", None]])
    book = load_workbook(second)
    book.active["A2"].font = Font(italic=True)
    book.save(second)
    assert not eligible([first, second])[0]
    with pytest.raises(ValueError, match="different styles"):
        merge([first, second], tmp_path / "out", "OPEN SEP")
