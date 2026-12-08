from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook

from template_saver import TemplateSaver


def month_dir(tmp_path) -> Path:
    folder = tmp_path / "11. NOVEMBER 2026"
    folder.mkdir()
    return folder


def output_frame(awbs):
    return pd.DataFrame({
        "AWB": list(awbs),
        "TGL_ENTRY": ["2026-11-01"] * len(awbs),
    })


def write_xlsx(path, headers, rows):
    book = Workbook()
    sheet = book.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    book.save(path)
    book.close()


def recovery_files(folder: Path):
    return sorted(folder.glob("OPEN *_RECOVERY*.xlsx"))


def test_dataframe_source_skips_recovery_when_complete(tmp_path):
    folder = month_dir(tmp_path)
    source = pd.DataFrame({
        "AWB": ["A1", "A2"],
        "COL": ["x", "y"],
    })
    TemplateSaver().recover_missing_awb(source, output_frame(["A1", "A2"]), folder)
    assert recovery_files(folder) == []


def test_dataframe_source_writes_missing_rows(tmp_path):
    folder = month_dir(tmp_path)
    source = pd.DataFrame({
        "AWB": ["A1", "A2", "A3"],
        "COL": ["x", "y", "z"],
        "TGL_ENTRY": ["2026-11-01"] * 3,
    })
    TemplateSaver().recover_missing_awb(source, output_frame(["A1", "A3"]), folder)
    files = recovery_files(folder)
    assert len(files) == 1
    recovered = pd.read_excel(files[0], dtype=str)
    assert recovered["AWB"].str.lstrip("'").tolist() == ["A2"]
    assert recovered["COL"].tolist() == ["y"]


def test_xlsx_path_does_not_call_read_excel(tmp_path, monkeypatch):
    folder = month_dir(tmp_path)
    source = folder / "OPEN LOAD.xlsx"
    headers = ["AWB"] + [f"COL{i}" for i in range(20)]
    rows = [
        [f"AWB{i:04d}"] + [f"v{i}_{j}" for j in range(20)]
        for i in range(30)
    ]
    write_xlsx(source, headers, rows)

    def boom(*args, **kwargs):
        raise MemoryError("full workbook load is forbidden")

    monkeypatch.setattr("template_saver.pd.read_excel", boom)
    monkeypatch.setattr("pandas.read_excel", boom)

    TemplateSaver().recover_missing_awb(
        source,
        output_frame([f"AWB{i:04d}" for i in range(30)]),
        folder,
    )
    assert recovery_files(folder) == []


def test_xlsx_path_streams_only_missing_rows(tmp_path, monkeypatch):
    folder = month_dir(tmp_path)
    source = folder / "OPEN LOAD.xlsx"
    headers = ["AWB", "SHIPPER", "COL"]
    rows = [
        ["'1001", "Alpha", "keep"],
        ["1002.0", "Beta", "drop-me"],
        ["1003", "Gamma", "keep"],
        ["1004", "Delta", "missing"],
    ]
    write_xlsx(source, headers, rows)

    def boom(*args, **kwargs):
        raise MemoryError("full workbook load is forbidden")

    monkeypatch.setattr("template_saver.pd.read_excel", boom)

    TemplateSaver().recover_missing_awb(
        source,
        output_frame(["1001", "1002", "1003"]),
        folder,
    )
    files = recovery_files(folder)
    assert len(files) == 1
    book = load_workbook(files[0], read_only=True, data_only=True)
    try:
        values = list(book.active.iter_rows(values_only=True))
    finally:
        book.close()
    assert values[0][:3] == ("AWB", "SHIPPER", "COL")
    assert values[1][0].lstrip("'") == "1004"
    assert values[1][1] == "Delta"
    assert values[1][2] == "missing"


def test_csv_path_streams_missing_rows(tmp_path):
    folder = month_dir(tmp_path)
    source = folder / "OPEN LOAD.csv"
    pd.DataFrame({
        "AWB": ["1", "2", "3"],
        "COL": ["a", "b", "c"],
    }).to_csv(source, index=False)

    TemplateSaver().recover_missing_awb(source, output_frame(["1", "3"]), folder)
    files = recovery_files(folder)
    assert len(files) == 1
    recovered = pd.read_excel(files[0], dtype=str)
    assert recovered["AWB"].str.lstrip("'").tolist() == ["2"]
    assert recovered["COL"].tolist() == ["b"]
