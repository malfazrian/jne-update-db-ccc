from pathlib import Path
import argparse

import pandas as pd

from config import load_app_config
from process_template import TemplateProcessor
from template_saver import TemplateSaver
from update_db import archive_file


def find_source(recorded_source: Path, archive_root: Path) -> Path:
    if recorded_source.exists():
        return recorded_source

    candidates = sorted(
        archive_root.rglob(
            f"{recorded_source.stem}_*{recorded_source.suffix}"
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(
            f"Source and archived source not found: {recorded_source}"
        )
    return candidates[0]


def load_processed_rt(result_rt: Path) -> pd.DataFrame:
    if not result_rt.exists():
        print(
            "Processed RT file not found; using empty RT fallback",
            flush=True,
        )
        return pd.DataFrame()

    processed_rt = pd.read_csv(result_rt, dtype=str)
    print(f"Processed RT rows: {len(processed_rt):,}", flush=True)
    return processed_rt


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--start-from",
        help="Resume from this processed-status stem, for example OPEN JUL",
    )
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    cfg = load_app_config()
    status_dir = base_dir / "data" / "status"
    archive_root = base_dir / "data" / "archive"
    result_rt = (
        base_dir / "data" / "result_query"
        / "processed_status_rt_data.csv"
    )

    print("RESUME STEP 6 : GENERATE TEMPLATE", flush=True)
    processed_rt = load_processed_rt(result_rt)

    status_files = sorted(status_dir.glob("* processed_status.csv"))
    if args.start_from:
        start_name = f"{args.start_from} processed_status.csv"
        start_index = next(
            (
                index
                for index, path in enumerate(status_files)
                if path.name == start_name
            ),
            None,
        )
        if start_index is None:
            raise ValueError(f"Status file not found: {start_name}")
        status_files = status_files[start_index:]

    from consolidate_open import (
        add_pending_close,
        close_files_in,
        consolidate_run_outputs,
        load_pending_close,
        original_source,
        pending_for,
        save_pending_close,
    )
    pending_path = base_dir / "temp" / "close_outputs_pending.json"
    pending_close = load_pending_close(pending_path)
    seen_close = {}
    output_folders = set()
    for index, status_file in enumerate(status_files, 1):
        file_stem = status_file.stem.replace(" processed_status", "")
        print(
            f"[{index}/{len(status_files)}] Processing {file_stem}",
            flush=True,
        )
        processed_awb = pd.read_csv(status_file, dtype=str)
        recorded_source = Path(processed_awb["SOURCE_FILE"].iloc[0])
        original = original_source(recorded_source)
        source_dir = original.parent
        output_folders.add(source_dir)
        if source_dir not in seen_close:
            seen_close[source_dir] = close_files_in(source_dir) - pending_for(
                pending_close, source_dir
            )
        recovery_source = find_source(recorded_source, archive_root)

        if recovery_source != recorded_source:
            print(
                f"Using archived source: {recovery_source}",
                flush=True,
            )

        saver = TemplateSaver()
        saver.recover_missing_awb(
            source_df=recovery_source,
            output_df=processed_awb,
            base_dir=source_dir,
        )

        processor = TemplateProcessor(
            df_awb=processed_awb,
            df_rt=processed_rt,
            ref_file=cfg.table_reference,
            output_file=f"{file_stem}.xlsx",
            split_by_status=True,
            split_by_periode=True,
            output_format="excel",
            base_dir=source_dir,
        )
        processor.process()

        now_close = close_files_in(source_dir)
        add_pending_close(pending_close, source_dir, now_close - seen_close[source_dir])
        seen_close[source_dir] = now_close
        save_pending_close(pending_path, pending_close)

        marker = recorded_source.parent / "original_archived"
        is_batch = original != recorded_source
        if original.exists() and (not is_batch or not marker.exists()):
            month_code = saver.get_month_code(processed_awb, source_dir)
            archive_file(
                original,
                month_code,
                archive_root=archive_root,
            )
            if original.exists():
                raise RuntimeError(f"Source still locked after archive: {original}")
            if is_batch:
                marker.write_text("archived", encoding="utf-8")
            print(
                f"Archived original source: {recorded_source}",
                flush=True,
            )

    remaining, errors = consolidate_run_outputs(output_folders, pending_close)
    save_pending_close(pending_path, remaining)
    if errors:
        details = "; ".join(f"{folder}: {exc}" for folder, exc in errors)
        raise RuntimeError(f"Consolidation failed: {details}") from errors[0][1]
    print("RESUME STEP 6 COMPLETED", flush=True)


if __name__ == "__main__":
    main()
