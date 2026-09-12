import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import pandas as pd
import sys
import subprocess
import traceback
from pathlib import Path
from openpyxl import load_workbook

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
from logger import DualLogger
from template_saver import TemplateSaver, fix_formula_cells_in_sheet
from config import load_app_config


def run_with_logging(pipeline, log_path):
    original_stdout = sys.stdout
    original_stderr = sys.stderr
    logger = DualLogger(log_path)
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

def make_step_dirs(base_temp, step):

    step_dir = base_temp / step

    upload_dir = step_dir / "upload"
    download_dir = step_dir / "download"

    ensure_folder(upload_dir)
    ensure_folder(download_dir)

    clear_folder_of_csvs(upload_dir)
    clear_folder_of_csvs(download_dir)

    return upload_dir, download_dir


def extract_unique_column(file, column):

    df = pd.read_csv(file, dtype=str)

    if column not in df.columns:
        return set()

    return set(df[column].dropna().unique())


def upload_and_extract(source_file, column, chunk_size, upload_dir, download_dir, merged_dir, tracker_dir):

    merged_result = upload_apex(
        source_path=source_file,
        chunk_size=chunk_size,
        upload_dir=upload_dir,
        download_dir=download_dir,
        merged_dir=merged_dir,
        tracker_dir=tracker_dir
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


def process_awb_file(file_index, file, processor_status, temp_dir, status_dir, chunk_size):

    file_path = Path(file)

    print(f"[STEP1][{file_path.name}] Starting")

    awb_numbers = get_data_from_file(file, col_name="AWB")

    if not awb_numbers:
        print(f"[STEP1][{file_path.name}] No AWB found")
        return set()

    worker_temp_dir = build_step1_worker_dir(temp_dir, file_index, file_path)
    tracker_dir = worker_temp_dir / "tracker"
    merged_dir = worker_temp_dir / "merged"

    ensure_folder(worker_temp_dir)
    ensure_folder(tracker_dir)
    ensure_folder(merged_dir)
    clear_folder_of_csvs(merged_dir)

    awb_upload, awb_download = make_step_dirs(worker_temp_dir, "awb")

    merged_result = upload_apex(
        source_path=file_path,
        chunk_size=chunk_size,
        upload_dir=awb_upload,
        download_dir=awb_download,
        merged_dir=merged_dir,
        tracker_dir=tracker_dir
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


# =========================
# CONFIG
# =========================
MAX_WORKERS = 4  # sesuaikan CPU (4–8 ideal)
MAX_SCAN_ROWS = 50

# =========================
# UTILS
# =========================
def _normalize(value):
    if value is None:
        return ""
    return str(value).strip().upper()


def _detect_header_info(file_path):
    """
    Detect header row, meta rows, header values, max_col
    """
    df_preview = pd.read_excel(
        file_path,
        header=None,
        nrows=MAX_SCAN_ROWS,
        dtype=object,
        engine="openpyxl"
    )

    header_row_idx = None

    for i in range(len(df_preview)):
        row = [_normalize(v) for v in df_preview.iloc[i].tolist()]
        non_empty = [v for v in row if v]

        if not non_empty:
            continue

        if "AWB" in non_empty or len(non_empty) >= 3:
            header_row_idx = i
            break

    if header_row_idx is None:
        return None

    header = [_normalize(v) for v in df_preview.iloc[header_row_idx].tolist()]

    while header and not header[-1]:
        header.pop()

    return {
        "header_row_idx": header_row_idx,
        "meta_rows": header_row_idx,
        "header": header,
        "max_col": len(header)
    }


def _read_data_fast(file_path, header_row_idx, max_col):
    """
    Fast read only data section
    """
    df = pd.read_excel(
        file_path,
        header=None,
        skiprows=header_row_idx + 1,
        usecols=range(max_col),
        dtype=object,
        engine="openpyxl"
    )

    if df.empty:
        return None

    df = df.where(pd.notna(df), None)

    mask = df.apply(
        lambda row: any(v not in (None, "") for v in row.tolist()),
        axis=1
    )

    df = df[mask]

    return df if not df.empty else None


def _merge_pair_ultra_fast(target_file, source_file):
    try:
        info = _detect_header_info(target_file)

        if not info:
            return f"[SKIP] {target_file.name}: header not found"

        header_row_idx = info["header_row_idx"]
        max_col = info["max_col"]

        # baca target + source
        df_target = _read_data_fast(target_file, header_row_idx, max_col)
        df_source = _read_data_fast(source_file, header_row_idx, max_col)

        if df_source is None:
            return f"[SKIP] {source_file.name}: no data"

        # concat super cepat
        df_merged = pd.concat(
            [df_target, df_source],
            ignore_index=True
        ) if df_target is not None else df_source

        # ambil meta + header sekali saja
        df_meta = pd.read_excel(
            target_file,
            header=None,
            nrows=header_row_idx + 1,
            dtype=object,
            engine="openpyxl"
        )

        # write sekali (super penting untuk speed)
        with pd.ExcelWriter(target_file, engine="openpyxl") as writer:
            df_meta.to_excel(writer, index=False, header=False)
            df_merged.to_excel(
                writer,
                index=False,
                header=False,
                startrow=header_row_idx + 1
            )

            # Teks berawalan '=' ikut ditulis openpyxl sebagai rumus. Rumusnya
            # tidak sah dan Excel menolak membuka file tanpa recovery, jadi
            # sel-selnya dikembalikan menjadi teks sebelum workbook disimpan.
            sheet = writer.book.active
            fix_formula_cells_in_sheet(sheet, df_meta, first_row=1)
            fix_formula_cells_in_sheet(sheet, df_merged, first_row=header_row_idx + 2)

        # delete source
        try:
            Path(source_file).unlink()
        except Exception:
            pass

        return f"[OK] {target_file.name} +{len(df_source)} rows"

    except Exception as e:
        return f"[ERROR] {target_file.name}: {e}"


# =========================
# MAIN FUNCTION
# =========================
def merge_open_monthly_files(base_path, months=3):

    open_files = get_recent_open_files(base_path=base_path, months=months)

    if not open_files:
        print("No files available")
        return

    grouped = {}
    pattern = re.compile(r"^(OPEN\s+[A-Z]{3,4})(?:\s+(\d+))?$", re.IGNORECASE)

    for file in open_files:
        path = Path(file)
        match = pattern.match(path.stem.strip())

        if not match:
            continue

        base_stem = match.group(1).upper()
        suffix = match.group(2)
        key = (path.parent, base_stem)

        if key not in grouped:
            grouped[key] = {"base": None, "parts": []}

        if suffix is None:
            grouped[key]["base"] = path
        else:
            grouped[key]["parts"].append((int(suffix), path))

    tasks = []

    for (_, base_stem), data in grouped.items():
        base_file = data["base"]
        part_files = sorted(data["parts"], key=lambda x: x[0])

        ordered = []

        if base_file:
            ordered.append(base_file)

        ordered.extend([p for _, p in part_files])

        if len(ordered) < 2:
            continue

        print(f"[GROUP] {base_stem} ({len(ordered)} files)")

        for i in range(0, len(ordered) - 1, 2):
            target = ordered[i]
            source = ordered[i + 1]
            tasks.append((target, source))

    # =========================
    # PARALLEL EXECUTION
    # =========================
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [
            executor.submit(_merge_pair_ultra_fast, t, s)
            for t, s in tasks
        ]

        for future in as_completed(futures):
            print(future.result())


# =========================
# MAIN
# =========================

def new_processed_rt_frame():
    """Return the empty RT result used when RT query steps are skipped."""
    return pd.DataFrame()


def main():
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
    clear_temp_subfolders(temp_dir)
    clear_folder_of_csvs(status_dir)
    clear_folder_of_csvs(rt_dir)
    clear_folder_of_csvs(fw_dir)
    clear_folder_of_csvs(result_dir)

    archive_root = base_dir / "data" / "archive"
    cleanup_old_archives(archive_root, days=cfg.archive_retention_days)

    processor_status = StatusProcessor(
        status_pod_excel_path=status_pod_excel_path
    )

    files = get_recent_open_files(base_path=cfg.input_base_path, months=cfg.input_months)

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
                    chunk_size
                ): file
                for file_index, file in enumerate(files, start=1)
            }

            for future in as_completed(future_to_file):
                file = future_to_file[future]

                try:
                    all_rt_numbers.update(future.result())
                except Exception as exc:
                    print(f"[STEP1][{Path(file).name}] Failed with error: {exc}")

    print(f"TOTAL RT FOUND : {len(all_rt_numbers)}")

    # =========================
    # STEP 2 - 5 : OPTIONAL
    # =========================

    processed_rt_df = new_processed_rt_frame()
    fw_numbers = set()
    rt_fw_numbers = set()

    if all_rt_numbers:

        print("STEP 2 : QUERY RT")

        rt_upload, rt_download = make_step_dirs(temp_dir, "rt")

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
            tracker_dir
        )

        print(f"TOTAL FW FOUND : {len(fw_numbers)}")

        # =========================
        # STEP 3 : QUERY FW
        # =========================

        if fw_numbers:

            print("STEP 3 : QUERY FW")

            fw_upload, fw_download = make_step_dirs(temp_dir, "fw")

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
                tracker_dir
            )

            print(f"TOTAL RT_FW FOUND : {len(rt_fw_numbers)}")

        # =========================
        # STEP 4 : RT FROM FW
        # =========================

        if rt_fw_numbers:

            print("STEP 4 : QUERY RT FROM FW")

            rt_fw_upload, rt_fw_download = make_step_dirs(temp_dir, "rt_fw")

            rt_fw_file = rt_dir / "all_rt_fw.csv"

            pd.DataFrame({
                "CONNOTE_RETURN_RT": list(rt_fw_numbers)
            }).to_csv(rt_fw_file, index=False)

            upload_apex(
                source_path=rt_fw_file,
                chunk_size=chunk_size,
                upload_dir=rt_fw_upload,
                download_dir=rt_fw_download,
                merged_dir=rt_dir,
                tracker_dir=tracker_dir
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

    files_for_template = [
        f.stem.replace(" processed_status", "")
        for f in status_dir.glob("* processed_status.csv")
    ]

    for file_stem in files_for_template:

        processed_df = pd.read_csv(
            status_dir / f"{file_stem} processed_status.csv",
            dtype=str
        )

        source_file = processed_df["SOURCE_FILE"].iloc[0]

        source_dir = Path(source_file).parent

        # =============================
        # READ ORIGINAL INPUT FILE
        # =============================

        if source_file.lower().endswith(".csv"):
            source_df = pd.read_csv(source_file, dtype=str)
        else:
            source_df = pd.read_excel(source_file, dtype=str)

        # =============================
        # RECOVER MISSING AWB
        # =============================

        saver = TemplateSaver()

        saver.recover_missing_awb(
            source_df=source_df,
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

        if source_file and os.path.exists(source_file):
            archive_file(source_file, month_code, archive_root=archive_root)

        processor_template.process()

    # # =========================
    # # STEP 7 : MERGE MONTHLY OPEN FILES
    # # =========================

    # print("STEP 8 : MERGE MONTHLY OPEN FILES")

    # merge_open_monthly_files(base_path=cfg.input_base_path, months=cfg.input_months)


if __name__ == "__main__":
    app_dir = Path(__file__).resolve().parent
    run_with_logging(main, app_dir / "temp" / "tracker" / "log.txt")
