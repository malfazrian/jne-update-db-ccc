from datetime import datetime

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment

from consolidate_open import stream_merge, consolidate_folder, stage_inputs, original_source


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


def test_pipeline_batches_archive_once_and_consolidate(monkeypatch, tmp_path):
    import pandas as pd
    from pathlib import Path
    from types import SimpleNamespace
    import update_db as pipeline
    month = tmp_path / "month"
    month.mkdir()
    source = month / "OPEN SEP.xlsx"
    create(source, [[str(i), None, "text"] for i in range(5)])
    monkeypatch.setattr(pipeline, "__file__", str(tmp_path / "update_db.py"))
    monkeypatch.setattr("consolidate_open.INPUT_BATCH_ROWS", 2)
    cfg = SimpleNamespace(table_reference="unused", status_pod_excel_path="unused",
                          posisi_file="unused", hub_file="unused", chunk_size=20000,
                          archive_retention_days=14, input_base_path=str(month),
                          input_months=1, step1_max_workers=1)
    monkeypatch.setattr(pipeline, "load_app_config", lambda: cfg)
    monkeypatch.setattr(pipeline, "get_recent_open_files", lambda **kw: [str(source)])
    monkeypatch.setattr(pipeline, "StatusProcessor", lambda **kw: None)
    def process(index, file, processor, temp, status, chunk_size, resume):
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
        return SimpleNamespace(process=save)
    monkeypatch.setattr(pipeline, "TemplateProcessor", template)
    pipeline.main()
    assert [p.name for p in month.glob("OPEN *.xlsx")] == ["OPEN SEP.xlsx"]
    with_source = load_workbook(source)
    assert with_source.active.max_row == 6
    with_source.close()
    assert len(list((tmp_path / "data" / "archive").rglob("OPEN SEP_*.xlsx"))) == 1
