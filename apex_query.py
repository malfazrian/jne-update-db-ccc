import shutil
import time
from pathlib import Path
import pandas as pd
from selenium.webdriver.common.by import By
from apex_ops import (
    start_driver, upload_csv_file, click_download_link, wait_for_download,
    login_to_apex, validate_uploaded_vs_downloaded,
    is_server_unhealthy, StaleReportError, UPLOAD_OK, UPLOAD_QUOTA, UPLOAD_FAIL
)
from data_ops import extract_awb_from_csv, extract_awb_from_excel, extract_all_awbs_from_folder, save_awbs_to_csv
from file_ops import (
    get_csv_files, split_csv_file, ensure_folder, clear_folder_of_csvs,
    update_tracker, is_already_done, get_tracker_value, merge_csv_files,
    get_base_filename, rename_csv_file_with_suffix
)
from config import load_app_config


# Jangan vonis server bermasalah dari sampel kecil (mis. 1 file sisa yang gagal).
MIN_HEALTH_SAMPLE = 4

# Kuota penarikan report bersifat sementara: tunggu di host yang sama.
QUOTA_WAIT_SECONDS = 60
QUOTA_MAX_WAIT_ROUNDS = 5

# Setelah semua host penuh, panen report yang sudah selesai lalu mulai putaran
# upload baru. Jeda ini mencegah polling agresif bila belum ada report yang siap.
APEX_CYCLE_WAIT_SECONDS = 60

# Batas tunggu untuk SATU file. Dulu satu deadline 90 menit dipakai bersama
# semua file, jadi satu report yang macet menghabiskan jatah file-file lain.
PER_FILE_DOWNLOAD_TIMEOUT = 60 * 60

# Batas umur report dihitung dari kolom 'Created Date' di tabel APEX, BUKAN
# dari saat bot mulai menunggu. Report yang dibuat lebih lama dari ini dan
# masih 'On Process' praktis tidak akan selesai — daripada menunggu satu
# deadline penuh lagi, langsung minta server membuatkan report baru.
MAX_REPORT_AGE = 75 * 60

MAX_FILE_RETRIES = 3


def prepare_reupload(file, tracker_path, retry_counts):
    """Rename before releasing ownership; quota refusals never call this."""
    base = get_base_filename(file.name)
    count = retry_counts.get(base, 0) + 1
    if count > MAX_FILE_RETRIES:
        raise RuntimeError(f"APEX retry exhausted: {base} after {MAX_FILE_RETRIES} retries")
    renamed = rename_csv_file_with_suffix(file, chr(96 + count))
    retry_counts[base] = count
    update_tracker(tracker_path, base, uploaded=False, uploaded_host="", downloaded=False)
    print(f"Retry {count}/{MAX_FILE_RETRIES}: {file.name} -> {renamed.name}")
    return renamed


def upload_with_quota_wait(driver, file_path: Path, wait_seconds: int = QUOTA_WAIT_SECONDS,
                           max_wait_rounds: int = QUOTA_MAX_WAIT_ROUNDS, sleeper=time.sleep):
    """Upload satu file; kalau kuota report penuh, tunggu lalu coba lagi.

    Kuota penuh (ORA-20900) bukan tanda server rusak — pindah host malah
    memaksa upload ulang semua file dari awal. Mengembalikan ``(status, message)``.
    """
    status, message = UPLOAD_FAIL, ""

    for round_no in range(max_wait_rounds + 1):
        status, message = upload_csv_file(driver, file_path.resolve())

        if status != UPLOAD_QUOTA:
            return status, message

        if round_no == max_wait_rounds:
            break

        print(
            f"⏳ Kuota report penuh untuk {file_path.name}, tunggu {wait_seconds} detik "
            f"({round_no + 1}/{max_wait_rounds})."
        )
        sleeper(wait_seconds)

    return status, message


def pending_files(upload_dir: Path, tracker_path: Path, state: str):
    return [
        file for file in sorted(upload_dir.glob("*.csv"))
        if not is_already_done(tracker_path, get_base_filename(file.name), state)
    ]


def files_uploaded_to_host(upload_dir: Path, tracker_path: Path, host: str):
    return [
        file for file in pending_files(upload_dir, tracker_path, "downloaded")
        if is_already_done(tracker_path, get_base_filename(file.name), "uploaded")
        and get_tracker_value(tracker_path, file.name, "uploaded_host") == host
    ]


def all_input_files_downloaded(upload_dir: Path, tracker_path: Path):
    files = list(upload_dir.glob("*.csv"))
    return bool(files) and all(
        is_already_done(tracker_path, get_base_filename(file.name), "downloaded")
        for file in files
    )


def normalize_awb(value):
    text = str(value).strip()

    if not text or text.lower() == "nan":
        return ""

    if text.startswith("'"):
        text = text[1:]

    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]

    return text


def load_upload_awb_set(file_path: Path) -> set[str]:
    try:
        df = pd.read_csv(file_path, header=None, usecols=[0], names=["AWB"], dtype=str)
    except Exception:
        return set()

    return {
        normalized
        for normalized in (normalize_awb(value) for value in df["AWB"])
        if normalized
    }


def load_download_awb_set(file_path: Path) -> set[str]:
    try:
        sample = pd.read_csv(file_path, nrows=1, dtype=str)
        columns_lower = [str(col).strip().lower() for col in sample.columns]

        if "awb" in columns_lower:
            awb_col = sample.columns[columns_lower.index("awb")]
        else:
            awb_col = sample.columns[0]

        df = pd.read_csv(file_path, usecols=[awb_col], dtype=str)
        source_series = df[awb_col]

    except Exception:
        try:
            df = pd.read_csv(file_path, header=None, usecols=[0], names=["AWB"], dtype=str)
            source_series = df["AWB"]
        except Exception:
            return set()

    return {
        normalized
        for normalized in (normalize_awb(value) for value in source_series)
        if normalized
    }


def write_awb_set_to_upload_csv(awb_set: set[str], output_path: Path):
    awb_list = [f"'{awb}" for awb in sorted(awb_set)]
    pd.DataFrame(awb_list).to_csv(output_path, index=False, header=False, encoding="utf-8")


def get_partial_download_dir(download_dir: Path, upload_file: Path) -> Path:
    partial_dir = download_dir / Path(get_base_filename(upload_file.name)).stem
    ensure_folder(partial_dir)
    return partial_dir


def move_download_to_partial_dir(downloaded_path: str, partial_dir: Path) -> Path:
    source = Path(downloaded_path)
    target = partial_dir / source.name

    if target.exists():
        target = partial_dir / f"{source.stem}_{int(time.time())}{source.suffix}"

    shutil.move(str(source), str(target))
    return target


def collect_partial_download_awb_set(partial_dir: Path) -> set[str]:
    awb_set = set()

    for csv_file in partial_dir.glob("*.csv"):
        awb_set.update(load_download_awb_set(csv_file))

    return awb_set


def merge_partial_folder_to_download_dir(partial_dir: Path, download_dir: Path, upload_file: Path):
    merged_file = merge_csv_files(
        input_folder=partial_dir,
        output_folder=download_dir,
        filename_prefix=upload_file.stem,
        date_suffix=False
    )

    if merged_file:
        clear_folder_of_csvs(partial_dir)
        try:
            partial_dir.rmdir()
        except OSError:
            pass

    return merged_file



def _harvest_report(driver, host, file, tracker_path, download_dir):
    """Panen satu report. Return True bila file sudah lengkap."""
    base_name = get_base_filename(file.name)
    deadline_ts = time.time() + PER_FILE_DOWNLOAD_TIMEOUT
    driver.refresh()
    time.sleep(2)
    try:
        driver.find_element(By.ID, "B49871477158701971").click()
        time.sleep(2)
    except Exception:
        pass

    filename = click_download_link(
        driver, file_prefix=file.stem, deadline_ts=deadline_ts,
        max_report_age=MAX_REPORT_AGE
    )
    downloaded_path = wait_for_download(
        download_dir.resolve(), base_file_name=file.stem,
        target_filename=filename
    )

    if downloaded_path and validate_uploaded_vs_downloaded(file, downloaded_path):
        partial_dir = get_partial_download_dir(download_dir, file)
        if partial_dir.exists() and any(partial_dir.glob("*.csv")):
            move_download_to_partial_dir(downloaded_path, partial_dir)
            merge_partial_folder_to_download_dir(partial_dir, download_dir, file)
        update_tracker(tracker_path, base_name, downloaded=True)
        return True

    if downloaded_path:
        partial_dir = get_partial_download_dir(download_dir, file)
        saved_partial = move_download_to_partial_dir(downloaded_path, partial_dir)
        uploaded_awbs = load_upload_awb_set(file)
        collected_awbs = collect_partial_download_awb_set(partial_dir)
        remaining_awbs = uploaded_awbs - collected_awbs
        print(
            f"Partial result disimpan: {saved_partial.name} "
            f"(success: {len(collected_awbs)}, remaining: {len(remaining_awbs)})"
        )
        if not remaining_awbs:
            merge_partial_folder_to_download_dir(partial_dir, download_dir, file)
            update_tracker(tracker_path, base_name, downloaded=True)
            return True

        write_awb_set_to_upload_csv(remaining_awbs, file)
    return False


def upload_apex(
    source_path: Path = Path("data"),
    chunk_size: int = 39999,
    upload_dir: Path = Path("data/to_upload"),
    download_dir: Path = Path("data/downloads"),
    merged_dir: Path = Path("data/merged"),
    tracker_dir: Path = Path("data/tracker"),
    resume: bool = False,
):
    """Proses APEX berbentuk siklus: upload semua host, lalu panen semua host."""
    cfg = load_app_config()
    hosts = cfg.apex_hosts
    tracker_path = tracker_dir / "status_tracker.csv"

    if resume:
        if not list(upload_dir.glob("*.csv")):
            raise ValueError(f"No saved chunks to resume: {upload_dir}")
        for file in pending_files(upload_dir, tracker_path, "downloaded"):
            host = get_tracker_value(tracker_path, file.name, "uploaded_host")
            if not is_already_done(tracker_path, get_base_filename(file.name), "uploaded") or host not in hosts:
                prepare_reupload(file, tracker_path, {})
    else:
        for folder in (tracker_dir, upload_dir, download_dir):
            ensure_folder(folder)
            clear_folder_of_csvs(folder)

        if source_path.is_file():
            print("Source adalah file:", source_path)
            if source_path.suffix == ".csv":
                awb_set = extract_awb_from_csv(str(source_path))
            elif source_path.suffix in (".xls", ".xlsx"):
                awb_set = extract_awb_from_excel(str(source_path))
            else:
                print("Format file tidak didukung:", source_path)
                return None
        elif source_path.is_dir():
            print("Source adalah folder:", source_path)
            awb_set = extract_all_awbs_from_folder(source_path)
        else:
            print("Path tidak ditemukan atau tidak valid:", source_path)
            return None

        if not awb_set:
            print("Tidak ada AWB ditemukan!")
            return None

        save_awbs_to_csv(awb_set, output_path=download_dir / "extracted_awbs.csv")
        for csv_file in get_csv_files(download_dir):
            split_csv_file(
                csv_file, upload_dir, chunk_size,
                base_name=f"update awb {source_path.stem}"
            )
        clear_folder_of_csvs(download_dir)


    if all_input_files_downloaded(upload_dir, tracker_path):
        return merge_csv_files(download_dir, merged_dir, f"Updated {source_path.stem}", date_suffix=False)

    print("Memulai siklus upload dan panen download APEX.")
    driver = start_driver(download_dir=download_dir)
    success = False
    cycle_no = 0
    retry_counts = {}

    try:
        while not all_input_files_downloaded(upload_dir, tracker_path):
            cycle_no += 1
            progress = False
            quota_seen = False
            reachable = False
            print(f"=== APEX cycle {cycle_no}: UPLOAD ===")

            for host in hosts:
                to_upload = pending_files(upload_dir, tracker_path, "uploaded")
                if not to_upload:
                    break
                url = f"https://dash-{host}.jne.co.id/apex/f?p=105:45:10414135546195:::::"
                print(f"Mencoba upload ke APEX host: {host}")
                try:
                    login_to_apex(
                        driver, url=url, username=cfg.apex_username,
                        password=cfg.apex_password
                    )
                    reachable = True
                except Exception as exc:
                    print(f"Login host {host} gagal: {exc}")
                    continue

                attempted = failed = 0
                for file in to_upload:
                    try:
                        status, _ = upload_with_quota_wait(driver, file)
                    except Exception as exc:
                        print(f"Upload gagal untuk {file.name}: {exc}")
                        status = UPLOAD_FAIL

                    if status == UPLOAD_QUOTA:
                        quota_seen = True
                        print(f"Kuota {host} penuh; lanjut host berikutnya.")
                        break

                    attempted += 1
                    if status == UPLOAD_OK:
                        update_tracker(
                            tracker_path, file.name, uploaded=True,
                            uploaded_host=host, downloaded=False
                        )
                        progress = True
                    else:
                        failed += 1
                        prepare_reupload(file, tracker_path, retry_counts)
                        progress = True  # a bounded retry is ready for the next host/cycle

                if is_server_unhealthy(failed, attempted, min_sample=MIN_HEALTH_SAMPLE):
                    print(
                        f"Server {host} bermasalah saat upload "
                        f"({failed}/{attempted} gagal); lanjut host berikutnya."
                    )

            print(f"=== APEX cycle {cycle_no}: PANEN DOWNLOAD ===")
            for host in hosts:
                owned_files = files_uploaded_to_host(upload_dir, tracker_path, host)
                if not owned_files:
                    continue
                url = f"https://dash-{host}.jne.co.id/apex/f?p=105:45:10414135546195:::::"
                print(f"Memanen {len(owned_files)} report dari APEX host: {host}")
                try:
                    login_to_apex(
                        driver, url=url, username=cfg.apex_username,
                        password=cfg.apex_password
                    )
                    reachable = True
                except Exception as exc:
                    print(f"Login host {host} untuk panen gagal: {exc}")
                    for file in owned_files:
                        prepare_reupload(file, tracker_path, retry_counts)
                    progress = True
                    continue

                for file in owned_files:
                    complete = False
                    try:
                        complete = _harvest_report(driver, host, file, tracker_path, download_dir)
                        if complete:
                            progress = True
                    except (StaleReportError, LookupError) as exc:
                        print(f"Report {file.name} perlu di-upload ulang: {exc}")
                    except TimeoutError as exc:
                        print(f"Report {file.name} belum siap: {exc}")
                    except Exception as exc:
                        print(f"Download gagal untuk {file.name}: {exc}")
                    if not complete:
                        # Outside the handler: exhausted retries must reach the run logger.
                        prepare_reupload(file, tracker_path, retry_counts)
                        progress = True

            if all_input_files_downloaded(upload_dir, tracker_path):
                print("Semua file yang di-upload sudah berhasil di-download.")
                success = True
                break

            waiting_reports = any(
                is_already_done(tracker_path, file.name, "uploaded")
                for file in pending_files(upload_dir, tracker_path, "downloaded")
            )
            if not progress and not quota_seen and not waiting_reports:
                reason = "host tidak dapat digunakan" if not reachable else "upload gagal permanen"
                print(f"APEX dihentikan: {reason}; tidak ada proses yang bisa ditunggu.")
                break

            if not progress:
                print(
                    f"Belum ada progres; tunggu {APEX_CYCLE_WAIT_SECONDS} detik "
                    "sebelum cycle berikutnya."
                )
                time.sleep(APEX_CYCLE_WAIT_SECONDS)
    finally:
        driver.quit()
        print("Browser ditutup.")

    if not success:
        print("Proses selesai tapi masih ada file yang belum berhasil di-download.")
        return None

    merged_result = merge_csv_files(
        download_dir, merged_dir, f"Updated {source_path.stem}", date_suffix=False
    )
    if merged_result:
        print(f"File hasil gabungan disimpan di: {merged_result}")
    return merged_result
