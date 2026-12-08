import shutil
import time
from pathlib import Path
import pandas as pd
from selenium.webdriver.common.by import By
from apex_ops import (
    start_driver, upload_csv_file, click_download_link, wait_for_download,
    login_to_apex, validate_uploaded_vs_downloaded,
    is_server_unhealthy, PendingReportError, StaleReportError, HostApiError,
    UPLOAD_OK, UPLOAD_QUOTA, UPLOAD_FAIL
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

# Fallback bila config tidak menyediakan nilai. Runtime memakai
# apex_per_file_download_timeout_minutes dan apex_max_report_age_minutes.
PER_FILE_DOWNLOAD_TIMEOUT_MINUTES = 60
MAX_REPORT_AGE_MINUTES = 75

MAX_FILE_RETRIES = 3


def prepare_reupload(file, tracker_path, retry_counts):
    """Rename before releasing ownership; quota refusals never call this.

    After MAX_FILE_RETRIES the run keeps going with a new retry batch instead
    of crashing STEP 1 (and blocking later files / later pipeline stages).
    """
    base = get_base_filename(file.name)
    count = retry_counts.get(base, 0) + 1
    if count > MAX_FILE_RETRIES:
        print(
            f"APEX retry exhausted: {base} after {MAX_FILE_RETRIES} retries; "
            "mulai batch retry baru"
        )
        count = 1
        retry_counts[base] = 0
    renamed = rename_csv_file_with_suffix(file, chr(96 + count))
    retry_counts[base] = count
    update_tracker(tracker_path, base, uploaded=False, uploaded_host="", downloaded=False)
    print(f"Retry {count}/{MAX_FILE_RETRIES}: {file.name} -> {renamed.name}")
    return renamed


def upload_with_quota_wait(driver, file_path: Path, wait_seconds: int = QUOTA_WAIT_SECONDS,
                           max_wait_rounds: int = 0, sleeper=time.sleep):
    """Upload satu file. Kuota penuh langsung dikembalikan (isi ulang setelah panen).

    ``max_wait_rounds`` default 0: jangan duduk menunggu kuota di host yang
    sama — panen report yang sudah selesai lalu upload lagi. Tes yang ingin
    retry kuota di tempat bisa mengisi ``max_wait_rounds``.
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


def _apex_url(host: str) -> str:
    return f"https://dash-{host}.jne.co.id/apex/f?p=105:45:10414135546195:::::"


def _upload_until_quota(
    driver, host, cfg, upload_dir, tracker_path, retry_counts,
):
    """Isi host sampai kuota penuh. Return (progress, quota_hit, reachable, attempted, failed)."""
    to_upload = pending_files(upload_dir, tracker_path, "uploaded")
    if not to_upload:
        return False, False, False, 0, 0

    print(f"Mencoba upload ke APEX host: {host}")
    try:
        login_to_apex(
            driver, url=_apex_url(host), username=cfg.apex_username,
            password=cfg.apex_password,
        )
    except Exception as exc:
        print(f"Login host {host} gagal: {exc}")
        return False, False, False, 0, 0

    progress = quota_hit = False
    attempted = failed = 0
    for file in to_upload:
        try:
            status, _ = upload_with_quota_wait(driver, file)
        except Exception as exc:
            print(f"Upload gagal untuk {file.name}: {exc}")
            status = UPLOAD_FAIL

        if status == UPLOAD_QUOTA:
            quota_hit = True
            print(f"Kuota {host} penuh; lanjut host berikutnya.")
            break

        attempted += 1
        if status == UPLOAD_OK:
            update_tracker(
                tracker_path, file.name, uploaded=True,
                uploaded_host=host, downloaded=False,
            )
            progress = True
        else:
            failed += 1
            prepare_reupload(file, tracker_path, retry_counts)
            progress = True

    return progress, quota_hit, True, attempted, failed


def _harvest_owned_files(
    driver, host, cfg, owned_files, tracker_path, download_dir, retry_counts,
    wait_while_processing=True,
):
    """Panen file milik host ini. Return (progress, downloaded, abandon_host).

    ``wait_while_processing=False``: On Process/On Push dilepas giliran (PendingReportError)
    supaya host lain yang 500/502 bisa di-fail-over di cycle yang sama. Pass kedua
    memakai True agar report yang masih antri ditunggu sampai deadline.
    """
    print(f"Memanen {len(owned_files)} report dari APEX host: {host}")
    try:
        login_to_apex(
            driver, url=_apex_url(host), username=cfg.apex_username,
            password=cfg.apex_password,
        )
    except Exception as exc:
        print(f"Login host {host} untuk panen gagal: {exc}")
        for file in owned_files:
            prepare_reupload(file, tracker_path, retry_counts)
        return True, 0, False

    progress = False
    downloaded = harvest_failed = harvest_attempted = 0
    abandon_host = False
    for file in owned_files:
        if abandon_host:
            prepare_reupload(file, tracker_path, retry_counts)
            progress = True
            continue
        try:
            complete = _harvest_report(
                driver, host, file, tracker_path, download_dir,
                wait_while_processing=wait_while_processing,
            )
        except PendingReportError as exc:
            print(f"Report {file.name} belum siap: {exc}")
            continue
        except HostApiError as exc:
            print(f"Report {file.name} API error di {host}: {exc}")
            harvest_failed += 1
            harvest_attempted += 1
            complete = False
        except (StaleReportError, LookupError) as exc:
            print(f"Report {file.name} perlu di-upload ulang: {exc}")
            complete = False
        except TimeoutError as exc:
            print(f"Report {file.name} belum siap: {exc}")
            complete = False
        except Exception as exc:
            print(f"Download gagal untuk {file.name}: {exc}")
            complete = False
        else:
            if complete:
                downloaded += 1
                progress = True
                continue
        prepare_reupload(file, tracker_path, retry_counts)
        progress = True
        if is_server_unhealthy(
            harvest_failed, harvest_attempted,
            min_sample=min(MIN_HEALTH_SAMPLE, max(1, len(owned_files))),
        ):
            print(
                f"Server {host} bermasalah saat panen "
                f"({harvest_failed}/{harvest_attempted} API 500/502); "
                "pindah ke host lain."
            )
            abandon_host = True
    return progress, downloaded, abandon_host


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



def _harvest_timeouts():
    """Batas tunggu panen (detik) dari config, dengan fallback ke konstanta modul."""
    cfg = load_app_config()
    per_file_minutes = getattr(
        cfg, "apex_per_file_download_timeout_minutes", PER_FILE_DOWNLOAD_TIMEOUT_MINUTES
    )
    max_age_minutes = getattr(
        cfg, "apex_max_report_age_minutes", MAX_REPORT_AGE_MINUTES
    )
    if not isinstance(per_file_minutes, (int, float)) or per_file_minutes <= 0:
        per_file_minutes = PER_FILE_DOWNLOAD_TIMEOUT_MINUTES
    if not isinstance(max_age_minutes, (int, float)) or max_age_minutes <= 0:
        max_age_minutes = MAX_REPORT_AGE_MINUTES
    return int(per_file_minutes) * 60, int(max_age_minutes) * 60


def _harvest_report(driver, host, file, tracker_path, download_dir,
                    wait_while_processing=True):
    """Panen satu report. Return True bila file sudah lengkap."""
    base_name = get_base_filename(file.name)
    per_file_timeout, max_report_age = _harvest_timeouts()
    deadline_ts = time.time() + per_file_timeout
    driver.refresh()
    time.sleep(2)
    try:
        driver.find_element(By.ID, "B49871477158701971").click()
        time.sleep(2)
    except Exception:
        pass

    filename = click_download_link(
        driver, file_prefix=file.stem, deadline_ts=deadline_ts,
        max_report_age=max_report_age,
        max_api_error_rounds=1,
        wait_while_processing=wait_while_processing,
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
    """Siklus: isi semua host sehat sampai kuota, lalu scan panen/error."""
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
    unhealthy_hosts = set()

    try:
        while not all_input_files_downloaded(upload_dir, tracker_path):
            cycle_no += 1
            progress = False
            quota_seen = False
            reachable = False
            hosts_for_upload = [h for h in hosts if h not in unhealthy_hosts]
            if not hosts_for_upload:
                print("Semua host ditandai bermasalah; coba lagi dari awal.")
                unhealthy_hosts.clear()
                hosts_for_upload = list(hosts)

            print(f"=== APEX cycle {cycle_no}: UPLOAD semua host, lalu PANEN ===")
            for host in hosts:
                if host in unhealthy_hosts:
                    owned_files = files_uploaded_to_host(upload_dir, tracker_path, host)
                    if owned_files:
                        print(
                            f"Skip {host}: host ditandai bermasalah; "
                            f"upload ulang {len(owned_files)} file."
                        )
                        for file in owned_files:
                            prepare_reupload(file, tracker_path, retry_counts)
                        progress = True
                    continue
                to_upload = pending_files(upload_dir, tracker_path, "uploaded")
                if not to_upload:
                    continue
                up_progress, quota_hit, host_reachable, attempted, failed = (
                    _upload_until_quota(
                        driver, host, cfg, upload_dir, tracker_path,
                        retry_counts,
                    )
                )
                progress = progress or up_progress
                quota_seen = quota_seen or quota_hit
                reachable = reachable or host_reachable
                if is_server_unhealthy(
                    failed, attempted, min_sample=MIN_HEALTH_SAMPLE
                ):
                    print(
                        f"Server {host} bermasalah saat upload "
                        f"({failed}/{attempted} gagal); lanjut host berikutnya."
                    )
                    unhealthy_hosts.add(host)

            downloaded_any = 0
            for host in hosts:
                if host in unhealthy_hosts:
                    continue
                owned_files = files_uploaded_to_host(upload_dir, tracker_path, host)
                if not owned_files:
                    continue
                hv_progress, downloaded, abandon_host = _harvest_owned_files(
                    driver, host, cfg, owned_files, tracker_path,
                    download_dir, retry_counts,
                    wait_while_processing=False,
                )
                progress = progress or hv_progress
                downloaded_any += downloaded
                reachable = True
                if abandon_host:
                    unhealthy_hosts.add(host)

            still_to_upload = pending_files(upload_dir, tracker_path, "uploaded")
            waiting_reports = any(
                is_already_done(tracker_path, get_base_filename(file.name), "uploaded")
                for file in pending_files(upload_dir, tracker_path, "downloaded")
            )
            if still_to_upload and (progress or downloaded_any):
                print(
                    f"{len(still_to_upload)} file belum ter-upload; "
                    "isi host sehat lagi sebelum menunggu On Process."
                )
            elif waiting_reports:
                for host in hosts:
                    if host in unhealthy_hosts:
                        continue
                    owned_files = files_uploaded_to_host(upload_dir, tracker_path, host)
                    if not owned_files:
                        continue
                    print(
                        f"Menunggu {len(owned_files)} report yang masih diproses di {host}"
                    )
                    hv_progress, downloaded, abandon_host = _harvest_owned_files(
                        driver, host, cfg, owned_files, tracker_path,
                        download_dir, retry_counts,
                        wait_while_processing=True,
                    )
                    progress = progress or hv_progress
                    reachable = True
                    if abandon_host:
                        unhealthy_hosts.add(host)

            if all_input_files_downloaded(upload_dir, tracker_path):
                print("Semua file yang di-upload sudah berhasil di-download.")
                success = True
                break

            waiting_reports = any(
                is_already_done(tracker_path, get_base_filename(file.name), "uploaded")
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
