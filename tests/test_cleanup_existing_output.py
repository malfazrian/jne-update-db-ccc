import json
from datetime import datetime
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment

import cleanup_existing_output as cleanup


def fixture(path, statuses=("On Process", "Invalid AWB", "Success")):
    book = Workbook()
    sheet = book.active
    sheet.title = "DATA"
    sheet.append(["AWB", "PERIODE", "STATUS_POD_UPDATE", "DATE", "AMOUNT", "TEXT"])
    sheet.column_dimensions["B"].width = 29
    sheet.freeze_panes = "D2"
    for index, status in enumerate(statuses, 2):
        sheet.append(["000123", "9.0.September 2026.0", status,
                      datetime(2026, 9, 14), 123.45, '=literal r="A99" & <x>'])
        sheet.cell(index, 6).data_type = "s"
        sheet.cell(index, 2).font = Font(name="Arial", bold=True, color="FF123456")
        sheet.cell(index, 2).fill = PatternFill("solid", fgColor="FFFFFF00")
        sheet.cell(index, 2).alignment = Alignment(horizontal="center")
        sheet.cell(index, 5).number_format = '#,##0.00'
        sheet.row_dimensions[index].height = 20 + index
    book.save(path)


def rows(path):
    book = load_workbook(path)
    try:
        return list(book.active.values)
    finally:
        book.close()


def test_cleanup_preserves_cells_styles_and_existing_blank(tmp_path):
    source = tmp_path / "OPEN SEP.xlsx"
    fixture(source)
    original = source.read_bytes()
    blank_dir = tmp_path / "BLANK"
    blank_dir.mkdir()
    existing = blank_dir / "BLANK.xlsx"
    fixture(existing)
    existing_bytes = existing.read_bytes()
    counts = cleanup.clean_folder(tmp_path)
    assert counts == dict(total=3, kept=2, blank=1, periode=3)
    assert existing.read_bytes() == existing_bytes
    moved = blank_dir / "BLANK 1.xlsx"
    assert [r[2] for r in rows(source)[1:]] == ["On Process", "Success"]
    assert rows(moved)[1][2] == "Invalid AWB"
    assert all(r[1] == "9.September 2026" for r in rows(source)[1:] + rows(moved)[1:])
    for path, heights in ((source, [22, 24]), (moved, [23])):
        book = load_workbook(path)
        sheet = book.active
        assert sheet.column_dimensions["B"].width == 29
        assert sheet.freeze_panes == "D2"
        for index, height in enumerate(heights, 2):
            assert sheet.cell(index, 1).value == "000123"
            assert sheet.cell(index, 6).value == '=literal r="A99" & <x>'
            assert sheet.cell(index, 6).data_type == "s"
            assert sheet.cell(index, 2).font.bold
            assert sheet.cell(index, 2).fill.fgColor.rgb == "FFFFFF00"
            assert sheet.cell(index, 5).number_format == '#,##0.00'
            assert sheet.row_dimensions[index].height == height
        book.close()
    archives = list((tmp_path / "_cleanup_archive").iterdir())
    assert (archives[0] / source.name).read_bytes() == original
    assert json.loads((archives[0] / "transaction.json").read_text())["state"] == "completed"
    after = source.read_bytes()
    cleanup.clean_folder(tmp_path)
    assert source.read_bytes() == after
    assert len(list(blank_dir.iterdir())) == 2


def test_preview_and_all_invalid_idempotence(tmp_path):
    source = tmp_path / "CLOSE 1.xlsx"
    fixture(source, ["Invalid AWB", "Invalid AWB"])
    before = source.read_bytes()
    cleanup.clean_folder(tmp_path, check=True)
    assert source.read_bytes() == before
    assert not (tmp_path / "BLANK").exists()
    assert not (tmp_path / "_cleanup_archive").exists()
    cleanup.clean_folder(tmp_path)
    assert len(rows(source)) == 1
    assert len(rows(tmp_path / "BLANK" / "BLANK.xlsx")) == 3
    cleanup.clean_folder(tmp_path)
    assert len(list((tmp_path / "BLANK").iterdir())) == 1


def test_later_unsupported_file_aborts_before_any_replacement(tmp_path):
    first, second = tmp_path / "OPEN SEP 1.xlsx", tmp_path / "OPEN SEP 2.xlsx"
    fixture(first)
    fixture(second)
    book = load_workbook(second)
    book.active["F2"] = "=1+1"
    book.save(second)
    originals = [p.read_bytes() for p in (first, second)]
    with pytest.raises(ValueError, match="Formula"):
        cleanup.clean_folder(tmp_path)
    assert [p.read_bytes() for p in (first, second)] == originals
    assert not (tmp_path / "BLANK").exists()


def test_publication_failure_restores_original(tmp_path, monkeypatch):
    source = tmp_path / "OPEN SEP.xlsx"
    fixture(source)
    before = source.read_bytes()
    replace = cleanup.os.replace
    calls = 0

    def fail_second(src, dst):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated network failure")
        return replace(src, dst)

    monkeypatch.setattr(cleanup.os, "replace", fail_second)
    with pytest.raises(OSError, match="simulated"):
        cleanup.clean_folder(tmp_path)
    assert source.read_bytes() == before
    assert not list((tmp_path / "BLANK").glob("*.xlsx"))
    journal = next((tmp_path / "_cleanup_archive").glob("*/transaction.json"))
    assert json.loads(journal.read_text())["state"] == "rolled_back"


@pytest.mark.parametrize("old,new", [(b'width="29"', b'width="30"'),
                                       (b'000123', b'000124')])
def test_verification_detects_unintended_changes(tmp_path, old, new):
    source, output, blank = [tmp_path / name for name in ("source.xlsx", "out.xlsx", "blank.xlsx")]
    fixture(source)
    counts = cleanup.repair_file(source, output, blank)
    with ZipFile(output) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    assert old in entries[cleanup.SHEET]
    entries[cleanup.SHEET] = entries[cleanup.SHEET].replace(old, new)
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    with pytest.raises(ValueError, match="changed|change"):
        cleanup.verify(source, output, blank, counts)


def test_pending_transaction_blocks_retry(tmp_path):
    fixture(tmp_path / "OPEN SEP.xlsx")
    archive = tmp_path / "_cleanup_archive" / "interrupted"
    archive.mkdir(parents=True)
    (archive / "transaction.json").write_text('{"state":"prepared"}')
    with pytest.raises(RuntimeError, match="Unfinished"):
        cleanup.clean_folder(tmp_path)


def test_empty_cells_and_rows_do_not_swallow_following_xml():
    from io import BytesIO
    header = b'<row r="1"><c r="A1" t="inlineStr"><is><t>PERIODE</t></is></c><c r="B1" t="inlineStr"><is><t>STATUS_POD_UPDATE</t></is></c></row>'
    patterns = cleanup.columns(header)
    row = b'<row r="2"><c r="A2" s="1"/><c r="B2" t="inlineStr"><is><t>Invalid AWB</t></is></c></row>'
    assert cleanup.transform(row, patterns) == (row, True, 0)
    sheet = b'<worksheet><sheetData>' + header + b'<row r="2"/>' + row.replace(b'2"', b'3"') + b'</sheetData></worksheet>'
    found = [xml for kind, xml in cleanup.chunks(BytesIO(sheet)) if kind == "row"]
    assert len(found) == 3
    assert found[1] == b'<row r="2"/>'


def test_shared_strings_keep_other_references_and_styles(tmp_path):
    xlsxwriter = pytest.importorskip("xlsxwriter")
    source = tmp_path / "CLOSE 1.xlsx"
    with xlsxwriter.Workbook(source) as book:
        sheet = book.add_worksheet()
        style = book.add_format({"bold": True, "bg_color": "yellow"})
        sheet.write_row(0, 0, ["AWB", "PERIODE", "STATUS_POD_UPDATE", "OTHER"])
        for row, status in enumerate(["Success", "Invalid AWB"], 1):
            sheet.write_string(row, 0, "000123")
            sheet.write_string(row, 1, "9.0.September 2026.0", style)
            sheet.write_string(row, 2, status)
            # Deliberately reuse PERIODE's shared string in an unrelated column.
            sheet.write_string(row, 3, "9.0.September 2026.0")
    with ZipFile(source) as archive:
        original_table = archive.read("xl/sharedStrings.xml")
    counts = cleanup.clean_folder(tmp_path)
    assert counts == dict(total=2, kept=1, blank=1, periode=2)
    for path in (source, tmp_path / "BLANK" / "BLANK.xlsx"):
        with ZipFile(path) as archive:
            assert archive.read("xl/sharedStrings.xml") == original_table
        book = load_workbook(path)
        assert book.active["A2"].value == "000123"
        assert book.active["B2"].value == "9.September 2026"
        assert book.active["B2"].font.bold
        assert book.active["B2"].fill.fgColor.rgb == "FFFFFF00"
        assert book.active["D2"].value == "9.0.September 2026.0"
        book.close()
    before = source.read_bytes()
    cleanup.clean_folder(tmp_path)
    assert source.read_bytes() == before
    # Consolidation's compatibility rules must remain unchanged.
    assert cleanup.metadata(source)[1] == "shared strings"


def test_rich_shared_period_aborts_safely(tmp_path):
    xlsxwriter = pytest.importorskip("xlsxwriter")
    source = tmp_path / "CLOSE 1.xlsx"
    with xlsxwriter.Workbook(source) as book:
        sheet = book.add_worksheet()
        sheet.write_row(0, 0, ["PERIODE", "STATUS_POD_UPDATE"])
        sheet.write_rich_string(1, 0, book.add_format({"bold": True}), "9.0.", "September 2026.0")
        sheet.write_string(1, 1, "Invalid AWB")
    before = source.read_bytes()
    with pytest.raises(ValueError, match="rich shared"):
        cleanup.clean_folder(tmp_path)
    assert source.read_bytes() == before


def test_inherited_excel_namespace_attributes_preserved(tmp_path):
    source = tmp_path / "CLOSE 1.xlsx"
    fixture(source)
    with ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    xml = entries[cleanup.SHEET]
    xml = xml.replace(b'<worksheet ', b'<worksheet xmlns:x14ac="http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac" ', 1)
    xml = xml.replace(b'<row ', b'<row x14ac:dyDescent="0.25" ')
    xml = xml.replace(b'<c ', b'<c x14ac:test="preserved" ')
    entries[cleanup.SHEET] = xml
    with ZipFile(source, "w", ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    counts = cleanup.clean_folder(tmp_path)
    assert counts == dict(total=3, kept=2, blank=1, periode=3)
    for path, count in ((source, 3), (tmp_path / "BLANK" / "BLANK.xlsx", 2)):
        with ZipFile(path) as archive:
            xml = archive.read(cleanup.SHEET)
            assert xml.count(b'x14ac:dyDescent="0.25"') == count
            assert xml.count(b'x14ac:test="preserved"') == count * 6
            cleanup.ET.fromstring(xml)  # Output retains valid namespace bindings.
        assert rows(path)[1][1] == "9.September 2026"


def test_plain_autofilter_preserved_with_workbook_filter_name(tmp_path):
    source = tmp_path / "OPEN SEP.xlsx"
    fixture(source)
    book = load_workbook(source)
    book.active.auto_filter.ref = "A1:F4"
    book.save(source)
    with ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    # Excel saves a revision UID on this otherwise plain filter.
    entries[cleanup.SHEET] = entries[cleanup.SHEET].replace(
        b'<worksheet ', b'<worksheet xmlns:xr="http://schemas.microsoft.com/office/spreadsheetml/2014/revision" ', 1
    ).replace(b'<autoFilter ', b'<autoFilter xr:uid="{TEST-UID}" ', 1)
    with ZipFile(source, "w", ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    expected_filter = cleanup.AUTO_FILTER.search(entries[cleanup.SHEET]).group()
    counts = cleanup.clean_folder(tmp_path)
    assert counts == dict(total=3, kept=2, blank=1, periode=3)
    for path in (source, tmp_path / "BLANK" / "BLANK.xlsx"):
        with ZipFile(path) as archive:
            assert cleanup.AUTO_FILTER.search(archive.read(cleanup.SHEET)).group() == expected_filter
            assert archive.read("xl/workbook.xml") == entries["xl/workbook.xml"]
        book = load_workbook(path)
        assert book.active.auto_filter.ref == "A1:F4"
        book.close()


def test_active_filter_still_rejected_without_changes(tmp_path):
    source = tmp_path / "OPEN SEP.xlsx"
    fixture(source)
    book = load_workbook(source)
    book.active.auto_filter.ref = "A1:F4"
    book.active.auto_filter.add_filter_column(2, ["Success"])
    book.save(source)
    before = source.read_bytes()
    with pytest.raises(ValueError, match="OPEN SEP.xlsx.*Active AutoFilter"):
        cleanup.clean_folder(tmp_path)
    assert source.read_bytes() == before
    assert not (tmp_path / "BLANK").exists()
