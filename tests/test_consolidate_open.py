from datetime import datetime

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment

from consolidate_open import (
    stream_merge,
    consolidate_folder,
    consolidate_run_outputs,
    stage_inputs,
    original_source,
    value_signature,
    xml_compatible_groups,
)


def create(path, rows, header=("AWB", "DATE", "TEXT")):
    wb = Workbook()
    ws = wb.active
    ws.append(header)
    ws.column_dimensions["A"].width = 25
    ws.freeze_panes = "A2"
    for row in rows:
        ws.append(row)
        ws.cell(ws.max_row, 2).number_format = "m/d/yyyy"
        ws.cell(ws.max_row, 1).font = Font(bold=True, color="FF001122")
        ws.cell(ws.max_row, 1).fill = PatternFill("solid", fgColor="FFFFFF00")
        ws.cell(ws.max_row, 1).alignment = Alignment(horizontal="right")
        if isinstance(row[-1], str) and row[-1].startswith("="):
            ws.cell(ws.max_row, 3).data_type = "s"
    wb.save(path)


def test_value_signature_treats_empty_string_as_empty_cell():
    workbook = Workbook()
    sheet = workbook.active
    explicit_empty = sheet.cell(1, 1, value="")
    blank = sheet.cell(1, 2, value=None)
    assert value_signature([explicit_empty]) == value_signature([blank])


def test_cell_merge_verifies_excel_numeric_precision(tmp_path):
    from zipfile import ZipFile, ZIP_DEFLATED
    source = tmp_path / "precision.xlsx"
    wb = Workbook()
    wb.active.append(["AWB", "VALUE"])
    wb.active.append(["001", 1.234567890123457])
    wb.save(source)
    # External Excel producers can store more digits than OpenPyXL writes.
    with ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    entries["xl/worksheets/sheet1.xml"] = entries["xl/worksheets/sheet1.xml"].replace(
        b"1.234567890123457", b"1.2345678901234567")
    with ZipFile(source, "w", ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    outputs, count = stream_merge([source], tmp_path / "out", "OPEN", engine="cells")
    assert count == 1
    result = load_workbook(outputs[0])
    try:
        assert result.active["A2"].value == "001"
        assert result.active["B2"].value == 1.234567890123457
    finally:
        result.close()


def test_missing_stream_input_preserves_original_error(tmp_path):
    from consolidate_open import stream_book
    with pytest.raises(FileNotFoundError):
        with stream_book(tmp_path / "missing.xlsx"):
            pass


def test_stream_merge_splits_and_preserves_values_styles(tmp_path):
    rows = [["'001", datetime(2026, 9, 14), "=literal"], ["'002", None, None], ["'003", datetime(2026, 9, 15), "x"]]
    first, second = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    create(first, rows[:2])
    create(second, rows[2:])
    outputs, total = stream_merge([first, second], tmp_path / "out", "OPEN SEP", limit=2)
    assert total == 3
    assert [p.name for p in outputs] == ["OPEN SEP.xlsx", "OPEN SEP 2.xlsx"]
    found = []
    for output in outputs:
        wb = load_workbook(output)
        ws = wb.active
        found.extend([list(row) for row in ws.iter_rows(min_row=2, values_only=True)])
        assert ws["A2"].font.bold
        assert ws["A2"].fill.fgColor.rgb == "FFFFFF00"
        assert ws["B2"].number_format == "m/d/yyyy"
        assert ws.column_dimensions["A"].width == 25
        assert ws.freeze_panes == "A2"
        wb.close()
    assert found == rows


def test_publish_archives_sources_and_ignores_recovery(tmp_path):
    create(tmp_path / "OPEN SEP.xlsx", [["1", None, "one"]])
    create(tmp_path / "OPEN SEP 1.xlsx", [["2", None, "two"]])
    recovery = tmp_path / "OPEN SEP_RECOVERY.xlsx"
    create(recovery, [["3", None, "keep"]])
    output = consolidate_folder(tmp_path, "SEP")
    assert [p.name for p in output] == ["OPEN SEP.xlsx"]
    assert not (tmp_path / "OPEN SEP 1.xlsx").exists()
    assert len(list((tmp_path / "_open_archive").rglob("OPEN SEP*.xlsx"))) == 2
    assert recovery.exists()


def test_close_consolidation_preserves_history_and_splits(tmp_path):
    from consolidate_open import consolidate_close_folder
    historical = tmp_path / "CLOSE 1.xlsx"
    create(historical, [["old", None, "history"]])
    before = historical.read_bytes()
    sources = [tmp_path / "CLOSE 25.xlsx", tmp_path / "CLOSE 26.xlsx"]
    create(sources[0], [["1", None, "one"], ["2", None, "two"]])
    create(sources[1], [["3", None, "three"]])
    outputs = consolidate_close_folder(tmp_path, sources, limit=2)
    assert len(outputs) == 2
    assert historical.read_bytes() == before
    assert not sources[1].exists()
    assert len(list((tmp_path / "_close_archive").rglob("CLOSE*.xlsx"))) == 2
    rows = []
    for output in outputs:
        wb = load_workbook(output)
        rows.extend(list(wb.active.values)[1:])
        wb.close()
    assert [row[0] for row in rows] == ["1", "2", "3"]


def test_xml_groups_leave_shared_string_files_unmerged(tmp_path):
    from zipfile import ZipFile, ZIP_DEFLATED
    from xml.etree import ElementTree as ET
    from consolidate_open import consolidate_close_folder
    first, second, poisoned = (
        tmp_path / "CLOSE 10.xlsx",
        tmp_path / "CLOSE 11.xlsx",
        tmp_path / "CLOSE 12.xlsx",
    )
    create(first, [["1", None, "one"]])
    create(second, [["2", None, "two"]])
    create(poisoned, [["3", None, "keep"]])
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    sst = ET.Element(f"{{{ns}}}sst")
    with ZipFile(poisoned) as zin, ZipFile(tmp_path / "poisoned.tmp", "w", ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name == "xl/worksheets/sheet1.xml":
                sheet = ET.fromstring(data)
                for cell in sheet.findall(f".//{{{ns}}}c"):
                    if cell.get("t") == "inlineStr":
                        inline = cell.find(f"{{{ns}}}is")
                        item = ET.SubElement(sst, f"{{{ns}}}si")
                        for child in list(inline):
                            item.append(child)
                        cell.remove(inline)
                        cell.set("t", "s")
                        ET.SubElement(cell, f"{{{ns}}}v").text = str(len(sst) - 1)
                data = ET.tostring(sheet)
            elif name == "[Content_Types].xml":
                types = ET.fromstring(data)
                ET.SubElement(
                    types,
                    "{http://schemas.openxmlformats.org/package/2006/content-types}Override",
                    PartName="/xl/sharedStrings.xml",
                    ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
                )
                data = ET.tostring(types)
            zout.writestr(name, data)
        zout.writestr("xl/sharedStrings.xml", ET.tostring(sst))
    (tmp_path / "poisoned.tmp").replace(poisoned)
    groups, skipped = xml_compatible_groups([first, second, poisoned])
    assert poisoned in [path for path, _reason in skipped]
    before = poisoned.read_bytes()
    outputs = consolidate_close_folder(tmp_path, [first, second, poisoned])
    assert poisoned.exists()
    assert poisoned.read_bytes() == before
    assert not second.exists()
    assert [path.name for path in outputs] == ["CLOSE 10.xlsx"]


def test_run_outputs_merge_only_pending_close_and_continue_after_failure(tmp_path):
    bad = tmp_path / "okt"
    good = tmp_path / "nov"
    bad.mkdir()
    good.mkdir()
    create(bad / "CLOSE 1.xlsx", [["1", None, "one"]])
    create(bad / "CLOSE 2.xlsx", [["2", None, "two"]], header=("OTHER", "DATE", "TEXT"))
    historical = good / "CLOSE 1.xlsx"
    create(historical, [["old", None, "history"]])
    before = historical.read_bytes()
    create(good / "CLOSE 8.xlsx", [["8", None, "a"]])
    create(good / "CLOSE 9.xlsx", [["9", None, "b"]])
    create(good / "OPEN NOV.xlsx", [["n1", None, "open"]])
    create(good / "OPEN NOV 1.xlsx", [["n2", None, "open2"]])
    remaining, errors = consolidate_run_outputs(
        [bad, good],
        pending_close={
            bad: set(bad.glob("CLOSE*.xlsx")),
            good: {good / "CLOSE 8.xlsx", good / "CLOSE 9.xlsx"},
        },
    )
    assert len(errors) == 1
    assert errors[0][0] == bad
    assert remaining[bad] == {bad / "CLOSE 1.xlsx", bad / "CLOSE 2.xlsx"}
    assert good not in remaining
    assert historical.read_bytes() == before
    assert not (good / "CLOSE 9.xlsx").exists()
    assert not (good / "OPEN NOV 1.xlsx").exists()
    assert (good / "OPEN NOV.xlsx").exists()
    assert (bad / "CLOSE 1.xlsx").exists()
    assert (bad / "CLOSE 2.xlsx").exists()


def test_close_schema_mismatch_leaves_sources_intact(tmp_path):
    from consolidate_open import consolidate_close_folder
    a, b = tmp_path / "CLOSE 1.xlsx", tmp_path / "CLOSE 2.xlsx"
    create(a, [["1", None, "one"]])
    create(b, [["2", None, "two"]], header=("OTHER", "DATE", "TEXT"))
    before = a.read_bytes(), b.read_bytes()
    with pytest.raises(ValueError, match="Column mismatch"):
        consolidate_close_folder(tmp_path)
    assert (a.read_bytes(), b.read_bytes()) == before


def test_mismatch_keeps_originals(tmp_path):
    first, second = tmp_path / "OPEN SEP.xlsx", tmp_path / "OPEN SEP 1.xlsx"
    create(first, [["1", None, "one"]])
    create(second, [["2", None, "two"]], header=("OTHER", "DATE", "TEXT"))
    before = first.read_bytes(), second.read_bytes()
    with pytest.raises(ValueError, match="Column mismatch"):
        consolidate_folder(tmp_path, "SEP")
    assert (first.read_bytes(), second.read_bytes()) == before


def test_staged_inputs_are_bounded_and_map_to_original(monkeypatch, tmp_path):
    monkeypatch.setattr("consolidate_open.INPUT_BATCH_ROWS", 2)
    source = tmp_path / "OPEN SEP.xlsx"
    create(source, [[str(i), None, "value"] for i in range(5)])
    parts = stage_inputs([source], tmp_path / "batches")
    assert len(parts) == 3
    assert all(original_source(part) == source for part in parts)
    assert source.exists()


def test_disk_backed_shared_strings(tmp_path):
    from zipfile import ZipFile, ZIP_DEFLATED
    from xml.etree import ElementTree as ET
    from consolidate_open import stream_book
    source = tmp_path / "source.xlsx"
    shared = tmp_path / "shared.xlsx"
    create(source, [["001", None, "rich text"]])
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    sst = ET.Element(f"{{{ns}}}sst")
    with ZipFile(source) as zin, ZipFile(shared, "w", ZIP_DEFLATED) as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name == "xl/worksheets/sheet1.xml":
                sheet = ET.fromstring(data)
                for cell in sheet.findall(f".//{{{ns}}}c"):
                    if cell.get("t") == "inlineStr":
                        inline = cell.find(f"{{{ns}}}is")
                        item = ET.SubElement(sst, f"{{{ns}}}si")
                        for child in list(inline):
                            item.append(child)
                        cell.remove(inline)
                        cell.set("t", "s")
                        ET.SubElement(cell, f"{{{ns}}}v").text = str(len(sst) - 1)
                data = ET.tostring(sheet)
            elif name == "[Content_Types].xml":
                types = ET.fromstring(data)
                ET.SubElement(types, "{http://schemas.openxmlformats.org/package/2006/content-types}Override",
                              PartName="/xl/sharedStrings.xml",
                              ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml")
                data = ET.tostring(types)
            zout.writestr(name, data)
        zout.writestr("xl/sharedStrings.xml", ET.tostring(sst))
    with stream_book(shared) as book:
        assert list(book.active.values)[1] == ("001", None, "rich text")


def test_formula_aborts_without_replacing_source(tmp_path):
    source = tmp_path / "OPEN SEP.xlsx"
    wb = Workbook()
    wb.active.append(["AWB"])
    wb.active.append(["=1+1"])
    wb.save(source)
    before = source.read_bytes()
    with pytest.raises(ValueError, match="Formula found"):
        consolidate_folder(tmp_path, "SEP")
    assert source.read_bytes() == before


def test_pipeline_processes_original_file_and_consolidates(monkeypatch, tmp_path):
    import pandas as pd
    from pathlib import Path
    from types import SimpleNamespace
    import update_db as pipeline
    month = tmp_path / "month"
    month.mkdir()
    source = month / "OPEN SEP.xlsx"
    create(source, [[str(i), None, "text"] for i in range(5)])
    historical_close = month / "CLOSE 1.xlsx"
    create(historical_close, [["old", None, "history"]])
    historical_bytes = historical_close.read_bytes()
    monkeypatch.setattr(pipeline, "__file__", str(tmp_path / "update_db.py"))
    monkeypatch.setattr("consolidate_open.INPUT_BATCH_ROWS", 2)
    def forbidden_staging(*args, **kwargs):
        pytest.fail("APEX input must remain the original file")
    monkeypatch.setattr("consolidate_open.stage_inputs", forbidden_staging)
    cfg = SimpleNamespace(table_reference="unused", status_pod_excel_path="unused",
                          posisi_file="unused", hub_file="unused", chunk_size=20000,
                          archive_retention_days=14, input_base_path=str(month),
                          input_months=1, step1_max_workers=1)
    monkeypatch.setattr(pipeline, "load_app_config", lambda: cfg)
    monkeypatch.setattr(pipeline, "get_recent_open_files", lambda **kw: [str(source)])
    monkeypatch.setattr(pipeline, "StatusProcessor", lambda **kw: None)
    processed_inputs = []
    def process(index, file, processor, temp, status, chunk_size, resume):
        processed_inputs.append(str(file))
        data = pd.read_excel(file, dtype=str)
        data["SOURCE_FILE"] = str(file)
        data.to_csv(status / f"{Path(file).stem} processed_status.csv", index=False)
        return set()
    monkeypatch.setattr(pipeline, "process_awb_file", process)
    monkeypatch.setattr(pipeline, "TemplateSaver", lambda: SimpleNamespace(
        recover_missing_awb=lambda **kw: None, get_month_code=lambda *a: "SEP"))
    def template(**kw):
        def save():
            from template_saver import TemplateSaver
            saver = TemplateSaver()
            saver.write_new_excel(kw["df_awb"][["AWB", "DATE", "TEXT"]],
                                  saver.get_next_open_filename(kw["base_dir"], "SEP", ".xlsx"))
            saver.write_new_excel(kw["df_awb"][["AWB", "DATE", "TEXT"]],
                                  saver.get_next_close_filename(kw["base_dir"], ".xlsx"))
        return SimpleNamespace(process=save)
    monkeypatch.setattr(pipeline, "TemplateProcessor", template)
    pipeline.main()
    assert processed_inputs == [str(source)]
    assert not (tmp_path / "temp" / "input_batches").exists()
    assert [p.name for p in month.glob("OPEN *.xlsx")] == ["OPEN SEP.xlsx"]
    with_source = load_workbook(source)
    assert with_source.active.max_row == 6
    with_source.close()
    assert len(list((tmp_path / "data" / "archive").rglob("OPEN SEP_*.xlsx"))) == 1
    close_outputs = {p.name: p for p in month.glob("CLOSE*.xlsx")}
    assert set(close_outputs) == {"CLOSE 1.xlsx", "CLOSE 2.xlsx"}
    assert historical_close.read_bytes() == historical_bytes
    wb = load_workbook(close_outputs["CLOSE 2.xlsx"])
    assert wb.active.max_row == 6
    wb.close()
