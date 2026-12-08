import json
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import pandas as pd
import sys
import traceback
from pathlib import Path

from process_status import StatusProcessor
from process_status_rt import RTStatusProcessor
from process_template import TemplateProcessor
from apex_query import upload_apex
from get_open_file import (
    get_recent_open_files,
    get_data_from_file,
    ensure_folder,
    clear_folder_of_csvs,
    clear_temp_subfolders
)
from logger import DEFAULT_LOG_RETENTION_DAYS, DualLogger
from template_saver import TemplateSaver
from config import load_app_config


def run_with_logging(pipeline, log_path, retention_days=None):
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    if retention_days is None:
        try:
            retention_days = load_app_config().log_retention_days
        except Exception:
            retention_days = DEFAULT_LOG_RETENTION_DAYS
    logger = DualLogger(log_path, retention_days=retention_days)
    sys.stdout = logger
    sys.stderr = logger

    try:
        result = pipeline()
    except KeyboardInterrupt:
        print(
            f"=== Run status: INTERRUPTED at "
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ==="
        )
        raise
    except BaseException:
        traceback.print_exc()
        print(
            f"=== Run status: FAILED at "
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ==="
        )
        raise
    else:
        print(
            f"=== Run status: COMPLETED at "
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ==="
        )
        return result
    finally:
        sys.stdout = original_stdout
        sys.stderr = original_stderr
        logger.close()


# =========================
# ARCHIVE FUNCTIONS
# =========================

def archive_file(source_file, month_code, archive_root):

    archive_root = Path(archive_root)

    today = datetime.today().strftime("%d%m%y")

    archive_dir = archive_root / today / month_code
    archive_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%H%M%S")

    target_path = archive_dir / f"{Path(source_file).stem}_{timestamp}{Path(source_file).suffix}"

    try:
        shutil.move(source_file, target_path)
    except PermissionError as exc:
        # If source is locked by another user/process, keep source in place and copy instead.
        if getattr(exc, "winerror", None) == 32:
            shutil.copy2(source_file, target_path)
            print(f"Source file is locked. Copied instead of moved -> {target_path}")
        else:
            raise


def cleanup_old_archives(archive_root, days=14):

    archive_root = Path(archive_root)

    if not archive_root.exists():
        return

    now = datetime.now()

    for folder in archive_root.iterdir():

        if not folder.is_dir():
            continue

        try:
            folder_date = datetime.strptime(folder.name, "%d%m%y")
        except:
            continue

        if now - folder_date > timedelta(days=days):

            print(f"Deleting old archive -> {folder}")

            shutil.rmtree(folder)


# =========================
# HELPER
# =========================

def make_step_dirs(base_temp, step, resume=False):

    step_dir = base_temp / step

    upload_dir = step_dir / "upload"
    download_dir = step_dir / "download"

    ensure_folder(upload_dir)
    ensure_folder(download_dir)

    if not resume:
        clear_folder_of_csvs(upload_dir)
        clear_folder_of_csvs(download_dir)

    return upload_dir, download_dir


def extract_unique_column(file, column):

    df = pd.read_csv(file, dtype=str)

    if column not in df.columns:
        return set()

    return set(df[column].dropna().unique())


def upload_and_extract(source_file, column, chunk_size, upload_dir, download_dir, merged_dir, tracker_dir, resume=False):

    from resume_update_db import query_stage
    merged_result = query_stage(
        source_path=source_file,
        chunk_size=chunk_size,
        upload_dir=upload_dir,
        download_dir=download_dir,
        merged_dir=merged_dir,
        tracker_dir=tracker_dir,
        resume=resume
    )

    if not merged_result:
        return set(), None

    return extract_unique_column(merged_result, column), merged_result


def build_step1_worker_dir(base_temp, file_index, file_path):

    safe_stem = "".join(
        char if char.isalnum() or char in ("-", "_") else "_"
        for char in file_path.stem
    ).strip("_")

    if not safe_stem:
        safe_stem = f"file_{file_index}"

    return base_temp / "step1_workers" / f"{file_index:02d}_{safe_stem}"


def process_awb_file(file_index, file, processor_status, temp_dir, status_dir, chunk_size, resume=False):

    file_path = Path(file)

    print(f"[STEP1][{file_path.name}] Starting")

    status_file = status_dir / f"{file_path.stem} processed_status.csv"
    if resume and status_file.exists():
        cached = pd.read_csv(status_file, dtype=str)
        return set(cached.loc[cached["Status_Update"] == "RU Origin", "CONNOTE_RETURN_RT"].dropna())

    worker_temp_dir = build_step1_worker_dir(temp_dir, file_index, file_path)
    upload_dir = worker_temp_dir / "awb" / "upload"
    can_resume = bool(
        resume and upload_dir.exists() and any(upload_dir.glob("*.csv"))
    )

    awb_numbers = {"saved"} if can_resume else get_data_from_file(file, col_name="AWB")

    if not awb_numbers:
        print(f"[STEP1][{file_path.name}] No AWB found")
        return set()

    tracker_dir = worker_temp_dir / "tracker"
    merged_dir = worker_temp_dir / "merged"

    ensure_folder(worker_temp_dir)
    ensure_folder(tracker_dir)
    ensure_folder(merged_dir)
    if not can_resume:
        clear_folder_of_csvs(merged_dir)

    awb_upload, awb_download = make_step_dirs(worker_temp_dir, "awb", resume=can_resume)

    merged_result = upload_apex(
        source_path=file_path,
        chunk_size=chunk_size,
        upload_dir=awb_upload,
        download_dir=awb_download,
        merged_dir=merged_dir,
        tracker_dir=tracker_dir,
        resume=can_resume
    )

    if not merged_result:
        print(f"[STEP1][{file_path.name}] Upload failed")
        return set()

    processed_df = processor_status.process_status(merged_result)

    if processed_df is None or processed_df.empty:
        print(f"[STEP1][{file_path.name}] No processed rows")
        return set()

    processed_df["SOURCE_FILE"] = str(file_path)
    processed_df.to_csv(
        status_dir / f"{file_path.stem} processed_status.csv",
        index=False
    )

    ru_origin = processed_df[
        processed_df["Status_Update"] == "RU Origin"
    ]

    if ru_origin.empty:
        print(f"[STEP1][{file_path.name}] Completed with 0 RT")
        return set()

    rt_numbers = set(ru_origin["CONNOTE_RETURN_RT"].dropna().astype(str).unique())

    print(f"[STEP1][{file_path.name}] Completed with {len(rt_numbers)} RT")

    return rt_numbers



def new_processed_rt_frame():
    """Return the empty RT result used when RT query steps are skipped."""
    return pd.DataFrame()


def main(resume=False):
    cfg = load_app_config()

    table_reference = cfg.table_reference
    status_pod_excel_path = cfg.status_pod_excel_path
    posisi_file = cfg.posisi_file
    hub_file = cfg.hub_file

    base_dir = Path(__file__).resolve().parent
    temp_dir = base_dir / "temp"
    tracker_dir = temp_dir / "tracker"

    chunk_size = cfg.chunk_size

    status_dir = base_dir / "data" / "status"
    rt_dir = base_dir / "data" / "rt"
    fw_dir = base_dir / "data" / "fw"
    result_dir = base_dir / "data" / "result_query"

    ensure_folder(temp_dir)
    ensure_folder(status_dir)
    ensure_folder(rt_dir)
    ensure_folder(fw_dir)
    ensure_folder(result_dir)

    # clear temp sub folders
    if not resume:
        clear_temp_subfolders(temp_dir)
        for completion in status_dir.glob("*.template_done"):
            completion.unlink()
        clear_folder_of_csvs(status_dir)
        clear_folder_of_csvs(rt_dir)
        clear_folder_of_csvs(fw_dir)
        clear_folder_of_csvs(result_dir)

    archive_root = base_dir / "data" / "archive"
    cleanup_old_archives(archive_root, days=cfg.archive_retention_days)

    processor_status = StatusProcessor(
        status_pod_excel_path=status_pod_excel_path
    )

    if resume:
        from resume_update_db import discover_sources
        files = discover_sources(base_dir)
    else:
        files = get_recent_open_files(base_path=cfg.input_base_path, months=cfg.input_months)
        (temp_dir / "run_sources.json").write_text(json.dumps([str(f) for f in files]), encoding="utf-8")

    resume_queries = resume and all(
        (status_dir / f"{Path(file).stem} processed_status.csv").exists() for file in files
    )
    if resume and not resume_queries:
        # New AWB results change the RT/FW input set. Invalidate derived artifacts
        # before STEP 1, so an interruption cannot reuse an older query result.
        for folder in (rt_dir, fw_dir, result_dir):
            clear_folder_of_csvs(folder)
        for step in ("rt", "fw", "rt_fw"):
            make_step_dirs(temp_dir, step)

    # =========================
    # STEP 1 : AWB
    # =========================

    print("STEP 1 : PROCESS AWB")

    all_rt_numbers = set()

    if not files:
        print("No input files found for STEP 1")
    else:
        step1_max_workers = max(
            1,
            min(cfg.step1_max_workers, len(files))
        )

        print(f"STEP 1 concurrency : {step1_max_workers} worker(s)")

        with ThreadPoolExecutor(max_workers=step1_max_workers) as executor:
            future_to_file = {
                executor.submit(
                    process_awb_file,
                    file_index,
                    file,
                    processor_status,
                    temp_dir,
                    status_dir,
                    chunk_size,
                    resume
                ): file
                for file_index, file in enumerate(files, start=1)
            }

            for future in as_completed(future_to_file):
                file = future_to_file[future]

                try:
                    all_rt_numbers.update(future.result())
                except Exception as exc:
                    print(f"[STEP1][{Path(file).name}] Failed with error: {exc}")

    if any(not (status_dir / f"{Path(file).stem} processed_status.csv").exists() for file in files):
        raise RuntimeError("Resume STEP 1 belum lengkap; tahap laporan belum dijalankan.")

    print(f"TOTAL RT FOUND : {len(all_rt_numbers)}")

    # =========================
    # STEP 2 - 5 : OPTIONAL
    # =========================

    processed_rt_df = new_processed_rt_frame()
    fw_numbers = set()
    rt_fw_numbers = set()

    if all_rt_numbers:

        print("STEP 2 : QUERY RT")

        rt_upload, rt_download = make_step_dirs(temp_dir, "rt", resume=resume_queries)

        rt_file = rt_dir / "all_rt.csv"

        pd.DataFrame({
            "CONNOTE_RETURN_RT": list(all_rt_numbers)
        }).to_csv(rt_file, index=False)

        fw_numbers, _ = upload_and_extract(
            rt_file,
            "NO_CNOTE_FW",
            chunk_size,
            rt_upload,
            rt_download,
            rt_dir,
            tracker_dir,
            resume=resume_queries
        )

        print(f"TOTAL FW FOUND : {len(fw_numbers)}")

        # =========================
        # STEP 3 : QUERY FW
        # =========================

        if fw_numbers:

            print("STEP 3 : QUERY FW")

            fw_upload, fw_download = make_step_dirs(temp_dir, "fw", resume=resume_queries)

            fw_file = fw_dir / "all_fw.csv"

            pd.DataFrame({
                "NO_CNOTE_FW": list(fw_numbers)
            }).to_csv(fw_file, index=False)

            rt_fw_numbers, _ = upload_and_extract(
                fw_file,
                "CONNOTE_RETURN_RT",
                chunk_size,
                fw_upload,
                fw_download,
                fw_dir,
                tracker_dir,
                resume=resume_queries
            )

            print(f"TOTAL RT_FW FOUND : {len(rt_fw_numbers)}")

        # =========================
        # STEP 4 : RT FROM FW
        # =========================

        if rt_fw_numbers:

            print("STEP 4 : QUERY RT FROM FW")

            rt_fw_upload, rt_fw_download = make_step_dirs(temp_dir, "rt_fw", resume=resume_queries)

            rt_fw_file = rt_dir / "all_rt_fw.csv"

            pd.DataFrame({
                "CONNOTE_RETURN_RT": list(rt_fw_numbers)
            }).to_csv(rt_fw_file, index=False)

            from resume_update_db import query_stage
            query_stage(
                source_path=rt_fw_file,
                chunk_size=chunk_size,
                upload_dir=rt_fw_upload,
                download_dir=rt_fw_download,
                merged_dir=rt_dir,
                tracker_dir=tracker_dir,
                resume=resume_queries
            )

        # =========================
        # STEP 5 : PROCESS RT
        # =========================

        print("STEP 5 : PROCESS RT")

        processor_rt = RTStatusProcessor(
            rt_folder=rt_dir,
            status_pod_file=status_pod_excel_path,
            posisi_file=posisi_file,
            hub_file=hub_file
        )

        processed_rt_df = processor_rt.process_rt()

        if processed_rt_df is not None:

            processed_rt_df.to_csv(
                result_dir / "processed_status_rt_data.csv",
                index=False
            )

        else:
            print("No RT numbers found, skipping RT/FW steps")

    # =========================
    # STEP 6 : TEMPLATE
    # =========================

    print("STEP 6 : GENERATE TEMPLATE")
    from consolidate_open import (
        add_pending_close,
        close_files_in,
        consolidate_run_outputs,
        load_pending_close,
        original_source,
        pending_for,
        save_pending_close,
    )
    pending_path = temp_dir / "close_outputs_pending.json"
    pending_close = load_pending_close(pending_path) if resume else {}
    if not resume:
        save_pending_close(pending_path, {})
    seen_close = {}

    files_for_template = [
        f.stem.replace(" processed_status", "")
        for f in status_dir.glob("* processed_status.csv")
    ]

    for file_stem in files_for_template:

        completion = status_dir / f"{file_stem}.template_done"
        if resume and completion.exists():
            print(f"Template sudah selesai: {file_stem}")
            continue

        processed_df = pd.read_csv(
            status_dir / f"{file_stem} processed_status.csv",
            dtype=str
        )

        source_file = processed_df["SOURCE_FILE"].iloc[0]

        original = original_source(source_file)
        source_dir = original.parent
        if source_dir not in seen_close:
            seen_close[source_dir] = close_files_in(source_dir) - pending_for(
                pending_close, source_dir
            )

        # =============================
        # READ ORIGINAL INPUT FILE
        # =============================

        from resume_step6 import find_source
        recovery_source = find_source(Path(source_file), archive_root) if resume else Path(source_file)

        # =============================
        # RECOVER MISSING AWB
        # =============================

        saver = TemplateSaver()

        saver.recover_missing_awb(
            source_df=recovery_source,
            output_df=processed_df,
            base_dir=source_dir
        )

        # =============================
        # GENERATE TEMPLATE
        # =============================

        processor_template = TemplateProcessor(
            df_awb=processed_df,
            df_rt=processed_rt_df,
            ref_file=table_reference,
            output_file=f"{file_stem}.xlsx",
            split_by_status=True,
            split_by_periode=True,
            output_format="excel",
            base_dir=source_dir
        )

        month_code = saver.get_month_code(processed_df, source_dir)

        processor_template.process()

        now_close = close_files_in(source_dir)
        add_pending_close(pending_close, source_dir, now_close - seen_close[source_dir])
        seen_close[source_dir] = now_close
        save_pending_close(pending_path, pending_close)

        archive_marker = Path(source_file).parent / "original_archived"
        is_batch = original != Path(source_file)
        if original.exists() and (not is_batch or not archive_marker.exists()):
            archive_file(str(original), month_code, archive_root=archive_root)
            if original.exists():
                raise RuntimeError(f"Source still present/locked after archive: {original}")
            if is_batch:
                archive_marker.write_text("archived", encoding="utf-8")

        completion.write_text("completed", encoding="utf-8")

    output_folders = {original_source(file).parent for file in files}
    remaining, errors = consolidate_run_outputs(output_folders, pending_close)
    save_pending_close(pending_path, remaining)
    if errors:
        details = "; ".join(f"{folder}: {exc}" for folder, exc in errors)
        raise RuntimeError(f"Consolidation failed: {details}") from errors[0][1]

    # Refresh seluruh populasi RT yang masih open setelah delivery selesai.
    # Tracker terpisah membuat chunk APEX dapat dilanjutkan dengan --resume.
    if getattr(cfg, "rt_refresh_enabled", False):
        print("STEP 7 : REFRESH OPEN RT DATABASE")
        from rt_db_refresh import refresh_open_rt
        refresh_open_rt(cfg, base_dir, resume=resume)
    else:
        print("STEP 7 : REFRESH OPEN RT DATABASE (disabled)")


if __name__ == "__main__":
    app_dir = Path(__file__).resolve().parent
    try:
        run_with_logging(main, app_dir / "temp" / "tracker" / "log.txt")
    except BaseException:
        # A delivery failure used to prevent the independent RT population
        # from ever being refreshed. Preserve the delivery error/exit status,
        # but still attempt the resumable RT refresh and log it separately.
        try:
            failed_cfg = load_app_config()
            if failed_cfg.rt_refresh_enabled:
                from rt_db_refresh import refresh_open_rt
                run_with_logging(
                    lambda: refresh_open_rt(failed_cfg, app_dir, resume=True),
                    app_dir / "temp" / "tracker" / "rt_refresh.log",
                )
        except BaseException:
            # run_with_logging already records the RT traceback. The original
            # delivery failure remains the primary process failure.
            pass
        raise
