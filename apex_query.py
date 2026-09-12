import os
import shutil
import time
from pathlib import Path
import pandas as pd
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
from apex_ops import (
    start_driver, upload_csv_file, click_download_link, wait_for_download,
    login_to_apex, klik_report_status_awb, validate_uploaded_vs_downloaded,
    is_server_unhealthy, StaleReportError, UPLOAD_OK, UPLOAD_QUOTA, UPLOAD_FAIL
)
from data_ops import extract_awb_from_csv, extract_awb_from_excel, extract_all_awbs_from_folder, save_awbs_to_csv
from file_ops import get_csv_files, split_csv_file, ensure_folder, clear_folder_of_csvs, update_tracker, is_already_done, all_downloaded, rename_csv_file_with_suffix, merge_csv_files, get_base_filename
from config import load_app_config


# Jangan vonis server bermasalah dari sampel kecil (mis. 1 file sisa yang gagal).
MIN_HEALTH_SAMPLE = 4

# Kuota penarikan report bersifat sementara: tunggu di host yang sama.
QUOTA_WAIT_SECONDS = 60
QUOTA_MAX_WAIT_ROUNDS = 5

# Batas tunggu untuk SATU file. Dulu satu deadline 90 menit dipakai bersama
# semua file, jadi satu report yang macet menghabiskan jatah file-file lain.
PER_FILE_DOWNLOAD_TIMEOUT = 60 * 60

# Batas umur report dihitung dari kolom 'Created Date' di tabel APEX, BUKAN
# dari saat bot mulai menunggu. Report yang dibuat lebih lama dari ini dan
# masih 'On Process' praktis tidak akan selesai — daripada menunggu satu
# deadline penuh lagi, langsung minta server membuatkan report baru.
MAX_REPORT_AGE = 75 * 60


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


def reset_pending_uploads(tracker_path: Path, upload_dir: Path):
    """Lupakan status upload file yang belum sempat di-download.

    Report hanya bisa diunduh dari host tempat file itu di-upload, jadi saat
    pindah host semua file yang belum selesai harus dikirim ulang di sana.
    """
    for file in upload_dir.glob("*.csv"):
        base_name = get_base_filename(file.name)
        if not is_already_done(tracker_path, base_name, "downloaded"):
            update_tracker(tracker_path, base_name, uploaded=False, downloaded=False)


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
    partial_dir = download_dir / upload_file.stem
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

def upload_apex(
    source_path: Path = Path("data"),
    chunk_size: int = 39999,
    upload_dir: Path = Path("data/to_upload"),
    download_dir: Path = Path("data/downloads"),
    merged_dir: Path = Path("data/merged"),
    tracker_dir: Path = Path("data/tracker")
):
    cfg = load_app_config()
    hosts = cfg.apex_hosts
    username = cfg.apex_username
    password = cfg.apex_password
    tracker_path = tracker_dir / "status_tracker.csv"
    upload_retry_limit = 3
    subfolders = [tracker_dir, upload_dir, download_dir]

    for folder in subfolders:
        ensure_folder(folder)
        clear_folder_of_csvs(folder)

    # DETEKSI: source_path bisa file ATAU folder
    awb_set = set()

    if source_path.is_file():
        print("Source adalah file:", source_path)
        if source_path.suffix == ".csv":
            awb_set = extract_awb_from_csv(str(source_path))
        elif source_path.suffix in [".xls", ".xlsx"]:
            awb_set = extract_awb_from_excel(str(source_path))
        else:
            print("Format file tidak didukung:", source_path)
            return

    elif source_path.is_dir():
        print("Source adalah folder:", source_path)
        awb_set = extract_all_awbs_from_folder(source_path)

    else:
        print("Path tidak ditemukan atau tidak valid:", source_path)
        return

    if not awb_set:
        print("Tidak ada AWB ditemukan!")
        return

    save_awbs_to_csv(awb_set, output_path=download_dir / "extracted_awbs.csv")

    for csv_file in get_csv_files(download_dir):
        split_csv_file(csv_file, upload_dir, chunk_size, base_name=f"update awb {source_path.stem}")

    clear_folder_of_csvs(download_dir)

    print("Memulai proses upload dan download ke server APEX.")
    driver = start_driver(download_dir=download_dir)
    success = False

    for host in hosts:
        print(f"Mencoba koneksi ke APEX host: {host}")
        apex_url_upload = f"https://dash-{host}.jne.co.id/apex/f?p=105:45:10414135546195:::::"

        try:
            login_to_apex(driver, url=apex_url_upload, username=username, password=password)

            upload_retry_limit = 3
            upload_retry_counts = {}
            retry_loop = True

            while retry_loop:
                to_upload = [f for f in upload_dir.glob("*.csv") if not is_already_done(tracker_path, get_base_filename(f.name), "uploaded")]
                failed_uploads = []

                quota_blocked = False
                attempted = 0

                for file in sorted(to_upload):
                    base_name = get_base_filename(file.name)
                    # Check retry count for this file
                    upload_retry_counts[base_name] = upload_retry_counts.get(base_name, 0)
                    if upload_retry_counts[base_name] > upload_retry_limit:
                        print(f"Melebihi batas retry untuk {base_name}, skip upload.")
                        continue
                    try:
                        status, _ = upload_with_quota_wait(driver, file)

                        if status == UPLOAD_QUOTA:
                            # Kuota host ini masih penuh setelah beberapa kali
                            # tunggu; sisa file diteruskan ke host lain (kuota
                            # tiap host terpisah), tanpa dihitung sebagai gagal.
                            print(f"⏭️ Kuota {host} belum pulih di {file.name}, pindah host.")
                            quota_blocked = True
                            break

                        attempted += 1
                        success = status == UPLOAD_OK
                        update_tracker(tracker_path, base_name, uploaded=success)
                        if not success:
                            failed_uploads.append(file)
                    except Exception as e:
                        print(f"Upload gagal untuk {file.name}: {e}")
                        attempted += 1
                        failed_uploads.append(file)

                if quota_blocked:
                    reset_pending_uploads(tracker_path, upload_dir)
                    raise RuntimeError("APEX_QUOTA_EXHAUSTED")

                failed_count = len(failed_uploads)

                if is_server_unhealthy(failed_count, attempted, min_sample=MIN_HEALTH_SAMPLE):
                    print(
                        f"🚨 Server {host} bermasalah saat upload "
                        f"({failed_count}/{attempted} gagal nyata, >51%). "
                        f"Pindah ke host berikutnya."
                    )
                    reset_pending_uploads(tracker_path, upload_dir)
                    raise RuntimeError("SERVER_UNHEALTHY_UPLOAD")

                if not failed_uploads:
                    retry_loop = False
                    break

                # Retry failed uploads with renaming and retry count
                renamed_files = []
                for file in failed_uploads:
                    base_name = get_base_filename(file.name)
                    upload_retry_counts[base_name] = upload_retry_counts.get(base_name, 0) + 1
                    if upload_retry_counts[base_name] > upload_retry_limit:
                        print(f"Melebihi batas retry untuk {base_name}, skip upload ulang.")
                        continue
                    suffix = chr(96 + upload_retry_counts[base_name])  # a, b, c, ...
                    new_file = rename_csv_file_with_suffix(file, suffix=suffix)
                    renamed_files.append(new_file)

                if not renamed_files:
                    retry_loop = False
                    break

                # Try to upload renamed files
                for file in renamed_files:
                    base_name = get_base_filename(file.name)
                    try:
                        status, _ = upload_with_quota_wait(driver, file)
                        update_tracker(tracker_path, base_name, uploaded=status == UPLOAD_OK)
                    except Exception as ue:
                        print(f"Gagal upload ulang {file.name}: {ue}")

            retry_loop = True
            retry_counts = {}

            while retry_loop:
                failed_downloads = []

                pending_downloads = [
                    f for f in sorted(upload_dir.glob("*.csv"))
                    if not is_already_done(tracker_path, get_base_filename(f.name), "downloaded")
                ]

                for file in pending_downloads:
                    base_name = get_base_filename(file.name)

                    # ⏱️ deadline dihitung ulang untuk tiap file
                    deadline_ts = time.time() + PER_FILE_DOWNLOAD_TIMEOUT

                    try:
                        driver.refresh()
                        time.sleep(2)

                        try:
                            driver.find_element(By.ID, "B49871477158701971").click()
                            time.sleep(2)
                        except:
                            pass

                        filename = click_download_link(
                            driver,
                            file_prefix=file.stem,
                            deadline_ts=deadline_ts,
                            max_report_age=MAX_REPORT_AGE
                        )

                        downloaded_path = wait_for_download(
                            download_dir.resolve(),
                            base_file_name=file.stem,
                            target_filename=filename
                        )

                        if downloaded_path and validate_uploaded_vs_downloaded(file, downloaded_path):
                            partial_dir = get_partial_download_dir(download_dir, file)

                            if partial_dir.exists() and any(partial_dir.glob("*.csv")):
                                move_download_to_partial_dir(downloaded_path, partial_dir)
                                merge_partial_folder_to_download_dir(partial_dir, download_dir, file)

                            update_tracker(tracker_path, base_name, downloaded=True)
                        else:
                            if downloaded_path:
                                partial_dir = get_partial_download_dir(download_dir, file)
                                saved_partial = move_download_to_partial_dir(downloaded_path, partial_dir)

                                uploaded_awb_set = load_upload_awb_set(file)
                                success_awb_set = collect_partial_download_awb_set(partial_dir)
                                remaining_awb_set = uploaded_awb_set - success_awb_set

                                print(
                                    f"⚠️ Partial result disimpan: {saved_partial.name} "
                                    f"(success: {len(success_awb_set)}, remaining: {len(remaining_awb_set)})"
                                )

                                if not remaining_awb_set:
                                    print(f"✅ Semua AWB {file.name} sudah terkumpul dari partial files.")
                                    merge_partial_folder_to_download_dir(partial_dir, download_dir, file)
                                    update_tracker(tracker_path, base_name, downloaded=True)
                                    continue

                                write_awb_set_to_upload_csv(remaining_awb_set, file)

                            failed_downloads.append(file)

                    except StaleReportError as e:
                        # Report-nya terdaftar tapi macet di antrian server sejak
                        # lama. Menunggu lebih lama tidak menolong — serahkan ke
                        # retry supaya server membuatkan report baru.
                        print(f"🥀 {file.name}: {e}")
                        failed_downloads.append(file)
                        continue

                    except LookupError as e:
                        # Report tidak terdaftar di host ini — menunggu sampai
                        # deadline percuma, langsung serahkan ke retry/host lain.
                        print(f"🔎 {file.name}: {e}")
                        failed_downloads.append(file)
                        continue

                    except TimeoutError as e:
                        print(f"⏱️ Skip {file.name}: {e}")
                        failed_downloads.append(file)
                        continue

                    except Exception as e:
                        print(f"❌ Download gagal untuk {file.name}: {e}")
                        failed_downloads.append(file)

                total_checked = len(pending_downloads)

                failed_count = len(failed_downloads)

                if is_server_unhealthy(failed_count, total_checked, min_sample=MIN_HEALTH_SAMPLE):
                    print(
                        f"🚨 Server {host} bermasalah saat download "
                        f"({failed_count}/{total_checked} gagal, >51%). "
                        f"Pindah ke host berikutnya."
                    )
                    for file in failed_downloads:
                        update_tracker(tracker_path, get_base_filename(file.name), uploaded=False, downloaded=False)
                    raise RuntimeError("SERVER_UNHEALTHY_DOWNLOAD")

                if not failed_downloads:
                    retry_loop = False
                    break

                # Retry untuk file gagal
                renamed_files = []
                for file in failed_downloads:
                    base_name = get_base_filename(file.name)
                    retry_counts[base_name] = retry_counts.get(base_name, 0) + 1

                    if retry_counts[base_name] > upload_retry_limit:
                        print(
                            f"Melebihi batas retry untuk {base_name}, "
                            "akan dilanjutkan di host berikutnya dengan sisa AWB."
                        )
                        continue

                    suffix = chr(96 + retry_counts[base_name])
                    new_file = rename_csv_file_with_suffix(file, suffix)
                    renamed_files.append(new_file)

                if not renamed_files:
                    retry_loop = False
                    break

                for file in renamed_files:
                    try:
                        klik_report_status_awb(driver)
                        status, _ = upload_with_quota_wait(driver, file)
                        update_tracker(tracker_path, get_base_filename(file.name),
                                       uploaded=status == UPLOAD_OK)
                    except Exception as ue:
                        print(f"Gagal upload ulang {file.name}: {ue}")
                continue

            if all_downloaded(tracker_path):
                print("Semua file yang di-upload sudah berhasil di-download.")
                success = True
                break
            else:
                # Reset status file yang belum selesai agar host berikutnya mengulang upload sisa AWB.
                for file in upload_dir.glob("*.csv"):
                    base_name = get_base_filename(file.name)
                    if not is_already_done(tracker_path, base_name, "downloaded"):
                        update_tracker(tracker_path, base_name, uploaded=False, downloaded=False)

                print("Beberapa file belum berhasil di-download di host ini. Mencoba host selanjutnya...")

        except Exception as e:
            print(f"Error di host {host}: {e}")
            continue

    if driver:
        driver.quit()
        print("Browser ditutup.")

    if not success:
        print("Proses selesai tapi ada file yang belum berhasil di-download dari semua host.")
        return None

    merged_result = merge_csv_files(download_dir, merged_dir, f"Updated {source_path.stem}", date_suffix=False)

    if merged_result:
        print(f"File hasil gabungan disimpan di: {merged_result}")
        return merged_result