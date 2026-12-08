from pathlib import Path
from types import SimpleNamespace

import duckdb
import pandas as pd

import rt_db_refresh


def write_rt(path: Path, rows):
    path.parent.mkdir(parents=True)
    pd.DataFrame(rows).to_parquet(path, index=False)


def test_export_open_rt_awbs_is_null_safe_and_unique(tmp_path):
    root = tmp_path / "db"
    write_rt(root / "tahun=2026/bulan=09/category=A/RT.parquet", [
        {"AWB": "'RT2", "STATUS_POD": None},
        {"AWB": "RT1", "STATUS_POD": "On Process"},
        {"AWB": "RT1", "STATUS_POD": "Undel"},
        {"AWB": "RT3", "STATUS_POD": " Return Shipper "},
        {"AWB": " ", "STATUS_POD": None},
    ])
    output, count = rt_db_refresh.export_open_rt_awbs(root, tmp_path / "open.csv")
    assert count == 2
    assert pd.read_csv(output)["AWB"].tolist() == ["RT1", "RT2"]


def test_refresh_queries_processes_and_ingests(monkeypatch, tmp_path):
    cfg = SimpleNamespace(
        rt_parquet_dir="db", chunk_size=20_000,
        status_pod_excel_path="status.xlsx", posisi_file="posisi.xlsx", hub_file="hub.xlsx",
        rt_ingestion_python="python.exe", rt_ingestion_script="rt_to_parquet.py",
    )
    source = tmp_path / "open.csv"
    source.write_text("AWB\nRT1\n", encoding="utf-8")
    merged = tmp_path / "merged.csv"
    merged.write_text("AWB\nRT1\n", encoding="utf-8")
    monkeypatch.setattr(rt_db_refresh, "export_open_rt_awbs", lambda *_: (source, 1))
    monkeypatch.setattr(rt_db_refresh, "query_stage", lambda **_: merged)
    monkeypatch.setattr(
        rt_db_refresh.RTStatusProcessor, "process_rt",
        lambda self, source_csv=None: pd.DataFrame({"AWB": ["RT1"]}),
    )
    ingested = []
    monkeypatch.setattr(rt_db_refresh, "ingest_processed_rt", lambda path, **_: ingested.append(path))
    output = rt_db_refresh.refresh_open_rt(cfg, tmp_path)
    assert output.is_file()
    assert ingested == [output]


def test_refresh_skips_ingest_when_disabled(monkeypatch, tmp_path):
    cfg = SimpleNamespace(
        rt_parquet_dir="db", chunk_size=20_000,
        status_pod_excel_path="status.xlsx", posisi_file="posisi.xlsx", hub_file="hub.xlsx",
        rt_ingestion_python="python.exe", rt_ingestion_script="rt_to_parquet.py",
    )
    source = tmp_path / "open.csv"
    source.write_text("AWB\nRT1\n", encoding="utf-8")
    merged = tmp_path / "merged.csv"
    merged.write_text("AWB\nRT1\n", encoding="utf-8")
    monkeypatch.setattr(rt_db_refresh, "export_open_rt_awbs", lambda *_: (source, 1))
    monkeypatch.setattr(rt_db_refresh, "query_stage", lambda **_: merged)
    monkeypatch.setattr(
        rt_db_refresh.RTStatusProcessor, "process_rt",
        lambda self, source_csv=None: pd.DataFrame({"AWB": ["RT1"]}),
    )
    ingested = []
    monkeypatch.setattr(rt_db_refresh, "ingest_processed_rt", lambda path, **_: ingested.append(path))
    output = rt_db_refresh.refresh_open_rt(cfg, tmp_path, ingest=False)
    assert output.is_file()
    assert ingested == []
