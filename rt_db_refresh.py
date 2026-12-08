"""Refresh every non-Return-Shipper RT snapshot through APEX and Parquet."""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd

from file_ops import ensure_folder
from process_status_rt import RTStatusProcessor
from resume_update_db import query_stage
from template_saver import save_excel_without_formulas


def export_open_rt_awbs(rt_root: str | Path, destination: str | Path) -> tuple[Path, int]:
    """Export unique RT AWBs whose raw STATUS_POD is not Return Shipper.

    COALESCE is intentional: a missing APEX status is still an open shipment.
    """
    rt_root = Path(rt_root)
    files = sorted(rt_root.glob("tahun=*/bulan=*/category=*/RT.parquet"))
    if not files:
        raise FileNotFoundError(f"Partisi DB RT tidak ditemukan: {rt_root}")

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect()
    try:
        frame = connection.execute(
            """
            SELECT DISTINCT regexp_replace(trim(cast(AWB AS varchar)), '^''', '') AS AWB
            FROM read_parquet(?, hive_partitioning=true, union_by_name=true)
            WHERE coalesce(upper(trim(cast(STATUS_POD AS varchar))), '') <> 'RETURN SHIPPER'
              AND nullif(regexp_replace(trim(cast(AWB AS varchar)), '^''', ''), '') IS NOT NULL
            ORDER BY AWB
            """,
            [[str(path) for path in files]],
        ).fetchdf()
    finally:
        connection.close()

    frame.to_csv(destination, index=False)
    return destination, len(frame)


def ingest_processed_rt(source: Path, *, python_executable: str | Path, script: str | Path) -> None:
    python_executable = Path(python_executable)
    script = Path(script)
    if not python_executable.is_file():
        raise FileNotFoundError(f"Python ingestion RT tidak ditemukan: {python_executable}")
    if not script.is_file():
        raise FileNotFoundError(f"Script ingestion RT tidak ditemukan: {script}")
    subprocess.run(
        [str(python_executable), str(script), "--source", str(source), "--force"],
        cwd=str(script.parent),
        check=True,
    )


def refresh_open_rt(
    cfg,
    base_dir: str | Path,
    *,
    resume: bool = False,
    ingest: bool = True,
) -> Path | None:
    """Query, transform, and upsert the complete open RT population."""
    base_dir = Path(base_dir)
    work = base_dir / "temp" / "rt_db_refresh"
    source = work / "open_rt_awb.csv"
    upload = work / "upload"
    download = work / "download"
    merged = work / "merged"
    tracker = work / "tracker"
    output_dir = work / "processed"
    for folder in (upload, download, merged, tracker, output_dir):
        ensure_folder(folder)

    source, count = export_open_rt_awbs(cfg.rt_parquet_dir, source)
    print(f"RT DB refresh: {count:,} AWB open (STATUS_POD != Return Shipper)")
    if not count:
        print("RT DB refresh dilewati: tidak ada AWB open.")
        return None

    apex_result = query_stage(
        source_path=source,
        chunk_size=cfg.chunk_size,
        upload_dir=upload,
        download_dir=download,
        merged_dir=merged,
        tracker_dir=tracker,
        resume=resume,
    )
    processor = RTStatusProcessor(
        rt_folder=str(merged),
        status_pod_file=cfg.status_pod_excel_path,
        posisi_file=cfg.posisi_file,
        hub_file=cfg.hub_file,
    )
    result = processor.process_rt(source_csv=str(apex_result))
    if result is None or result.empty:
        raise RuntimeError("Hasil proses refresh RT kosong; DB RT tidak diubah.")

    output = output_dir / f"OPEN RT REFRESH {datetime.now():%Y%m%d}.xlsx"
    temporary = output.with_suffix(".tmp.xlsx")
    try:
        save_excel_without_formulas(result, temporary, sheet_name="Update RT")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)

    if ingest:
        ingest_processed_rt(
            output,
            python_executable=cfg.rt_ingestion_python,
            script=cfg.rt_ingestion_script,
        )
        print(f"RT DB refresh selesai: {len(result):,} baris -> {output}")
    else:
        print(f"RT DB refresh tanpa ingest: {len(result):,} baris -> {output}")
    return output


def main(argv=None):
    import argparse

    from config import load_app_config

    parser = argparse.ArgumentParser(
        description="Refresh populasi RT open: export AWB, query APEX, proses template."
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Lanjutkan chunk APEX yang tertahan.",
    )
    parser.add_argument(
        "--no-ingest",
        action="store_true",
        help="Jangan panggil rt_to_parquet. Hanya tulis Excel OPEN RT REFRESH.",
    )
    args = parser.parse_args(argv)
    base_dir = Path(__file__).resolve().parent
    return refresh_open_rt(
        load_app_config(),
        base_dir,
        resume=args.resume,
        ingest=not args.no_ingest,
    )


if __name__ == "__main__":
    main()
