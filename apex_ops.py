import os
import time
import re
from datetime import datetime
from urllib.parse import unquote
from selenium import webdriver
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import NoSuchElementException, StaleElementReferenceException, TimeoutException
from pathlib import Path
from config import load_app_config
from file_ops import get_base_filename

def start_driver(download_dir: str, headless: bool | None = None):
    options = webdriver.ChromeOptions()

    if headless is None:
        headless = load_app_config().apex_headless

    prefs = {
        "download.default_directory": str(download_dir),
        "download.prompt_for_download": False,
        "directory_upgrade": True,
        "safebrowsing.enabled": True,
    }

    options.add_experimental_option("prefs", prefs)
    options.add_experimental_option('excludeSwitches', ['enable-logging'])
    options.add_argument("--log-level=3")
    if headless:
        options.add_argument("--headless")

    return webdriver.Chrome(options=options)

class LoginError(Exception):
    """Login ke APEX ditolak — kredensial salah ATAU host sedang bermasalah.

    Beberapa host kadang membalas 'Invalid Login Credentials' walau user dan
    password benar. Tanpa dideteksi, bot lanjut bekerja di halaman login dan
    membuang timeout 5 menit per file sebelum menyerah.
    """


def login_to_apex(driver, url, username, password, timeout=30):
    driver.get(url)
    time.sleep(2)

    # Sesi masih hidup: form upload langsung muncul, tidak perlu login lagi.
    # URL APEX memuat session id yang sudah kedaluwarsa, jadi membuka ulang
    # URL yang sama bisa mendarat di halaman login ATAU di form upload.
    if driver.find_elements(By.ID, "P45_BLOB_CONTENT"):
        return

    if driver.find_elements(By.NAME, "p_t01"):
        print("Login ke sistem...")
        driver.find_element(By.NAME, "p_t01").clear()
        driver.find_element(By.NAME, "p_t01").send_keys(username)
        driver.find_element(By.NAME, "p_t02").send_keys(password + Keys.RETURN)
        time.sleep(2)

    # Verifikasi: form upload muncul = login sukses.
    try:
        WebDriverWait(driver, timeout).until(
            EC.presence_of_element_located((By.ID, "P45_BLOB_CONTENT"))
        )
        return
    except TimeoutException:
        pass

    notif = ""
    for element in driver.find_elements(By.ID, "notification-message"):
        notif = element.text.strip()
        break

    if driver.find_elements(By.NAME, "p_t01"):
        raise LoginError(notif or "masih di halaman login setelah submit")

    raise LoginError(notif or "halaman upload tidak muncul setelah login")

def upload_file(driver, file_path: str, file_name: str, timeout: int = 5*60):
    full_file_path = Path(file_path).joinpath(file_name).resolve()
    print(f"Mengunggah file: {file_name}")

    if not full_file_path.is_file():
        raise FileNotFoundError(f"File tidak ditemukan: {full_file_path}")

    try:
        wait = WebDriverWait(driver, timeout)
        
        # Tunggu sampai input file tersedia
        upload_input = wait.until(
            EC.presence_of_element_located((By.ID, "P45_BLOB_CONTENT"))
        )
        upload_input.send_keys(str(full_file_path))
        print("File dikirim ke input.")

        # Klik tombol submit/upload
        submit_button = wait.until(
            EC.element_to_be_clickable((By.ID, "B49858870221701936"))
        )
        submit_button.click()

        print("File dikirim. Tunggu respon server...")
        time.sleep(5)
        driver.refresh()

    except Exception as e:
        print(f"Gagal upload {file_name}: {e}")

# Status hasil upload
UPLOAD_OK = "OK"        # server menerima file
UPLOAD_QUOTA = "QUOTA"  # antrian report penuh (ORA-20900) -> tunggu, jangan hitung gagal
UPLOAD_FAIL = "FAIL"    # error nyata (browser/koneksi/server)

# Pesan yang menandakan throttle kuota, bukan server bermasalah
QUOTA_MARKERS = ("ORA-20900", "sudah maksimum", "coba sesaat lagi")


def is_quota_message(message: str) -> bool:
    """True kalau pesan error dari APEX adalah limit penarikan report (throttle)."""
    text = (message or "").lower()
    return any(marker.lower() in text for marker in QUOTA_MARKERS)


def upload_csv_file(driver, full_file_path: Path, timeout=5*60, max_retry=5,
                    logger=None, form_timeout=60):
    """Upload satu CSV ke APEX.

    Mengembalikan tuple ``(status, message)`` dengan status berupa
    ``UPLOAD_OK`` / ``UPLOAD_QUOTA`` / ``UPLOAD_FAIL``.  Pemisahan QUOTA dari
    FAIL penting: kuota penuh hanya perlu ditunggu, sedangkan FAIL baru boleh
    dihitung sebagai indikasi server bermasalah.
    """
    log = logger or print
    log(f"Mengunggah file: {full_file_path.name}")

    if not full_file_path.is_file():
        raise FileNotFoundError(f"File tidak ditemukan: {full_file_path}")

    wait = WebDriverWait(driver, timeout)
    form_wait = WebDriverWait(driver, form_timeout)

    for attempt in range(max_retry):
        try:
            # Cari form upload. Timeout-nya pendek dan terpisah dari timeout
            # konfirmasi: kalau form tidak ada, artinya kita bukan di halaman
            # upload (mis. terlempar ke login) — menunggu lama tidak menolong.
            try:
                upload_input = form_wait.until(
                    EC.presence_of_element_located((By.ID, "P45_BLOB_CONTENT"))
                )
            except TimeoutException:
                log("Form upload tidak ditemukan — kemungkinan sesi habis / bukan halaman upload.")
                return UPLOAD_FAIL, "Form upload tidak ditemukan"

            upload_input.send_keys(str(full_file_path))
            log("File dikirim ke input.")

            # Klik Submit
            driver.find_element(By.ID, "B49858870221701936").click()

            # Tunggu hasil status upload
            log("Menunggu konfirmasi upload...")
            time.sleep(2)  # Tunggu sebentar sebelum cek
            wait.until(lambda d: d.find_element(By.ID, "messages"))

            # Cek status sukses
            if len(driver.find_elements(By.ID, "success-message")) > 0:
                log("Upload berhasil.")
                return UPLOAD_OK, ""

            # Cek status gagal
            elif len(driver.find_elements(By.ID, "notification-message")) > 0:
                notif = driver.find_element(By.ID, "notification-message").text

                if is_quota_message(notif):
                    log(f"Kuota penarikan report penuh: {notif}")
                    return UPLOAD_QUOTA, notif

                log(f"Upload gagal: {notif}")
                return UPLOAD_FAIL, notif

            log("Tidak ditemukan indikator berhasil/gagal.")
            return UPLOAD_FAIL, "Tidak ada indikator berhasil/gagal"

        except StaleElementReferenceException:
            time.sleep(2)
        except Exception as e:
            log(f"Gagal upload file: {e}")
            return UPLOAD_FAIL, str(e)

    log("Gagal upload setelah beberapa percobaan.")
    return UPLOAD_FAIL, "Habis percobaan"



def klik_report_status_awb(driver, timeout=10, max_retry=5):
    for attempt in range(max_retry):
        try:
            link = WebDriverWait(driver, timeout).until(
                EC.element_to_be_clickable((By.LINK_TEXT, "Report Status AWB"))
            )
            link.click()
            return
        except StaleElementReferenceException:
            print(f"StaleElementReferenceException pada klik_report_status_awb, mencoba ulang ({attempt + 1}/{max_retry})...")
            time.sleep(1)
        except Exception as e:
            print(f"Gagal klik tombol 'Report Status AWB': {e}")
            raise
    raise Exception("Gagal klik 'Report Status AWB' setelah beberapa percobaan.")

class StaleReportError(Exception):
    """Report sudah lama dibuat tapi tidak kunjung selesai di sisi server.

    Kolom 'Created Date' di tabel APEX menunjukkan kapan report DIMINTA, bukan
    kapan bot mulai menunggu.  Tanpa dibaca, report yang macet sejak beberapa
    jam lalu tetap ditunggu satu deadline penuh lagi oleh bot.
    """


class PendingReportError(Exception):
    """Report ada di host tapi belum bisa diunduh.

    Dipakai hanya kalau pemanggil ingin melepas giliran panen tanpa
    melepaskan kepemilikan. On Process dan Error On Push tetap ditunggu
    sampai basi atau deadline. Hanya API 500/502 yang memakai HostApiError.
    """


class HostApiError(Exception):
    """Report di host ini Error API 500/502 tanpa link download.

    Itu kegagalan host, bukan antrian. File di-upload ulang segera. Error
    On Push dihitung masih diproses, sama seperti On Process.
    """


def is_hard_api_error(error_text: str) -> bool:
    """True hanya untuk Error API 500/502. On Push dan teks lain bukan ini."""
    text = (error_text or "").upper()
    return "500" in text or "502" in text


_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
    # APEX kadang memakai locale Indonesia
    "MEI": 5, "AGU": 8, "AGS": 8, "OKT": 10, "DES": 12, "PEB": 2, "NOP": 11,
}


def parse_apex_created_date(text: str):
    """Ubah teks kolom Created Date APEX ('22-AUG-2026 10:40') jadi datetime.

    Mengembalikan None kalau formatnya tidak dikenali — pemanggil harus
    memperlakukannya sebagai 'umur tidak diketahui', bukan sebagai error.
    """
    if not text:
        return None

    m = re.search(
        r"(\d{1,2})[-/\s]([A-Za-z]{3,4})[-/\s](\d{4})(?:[\s,]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?",
        text.strip(),
    )
    if not m:
        return None

    month = _MONTHS.get(m.group(2).upper()[:3])
    if not month:
        return None

    try:
        return datetime(
            int(m.group(3)), month, int(m.group(1)),
            int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0),
        )
    except ValueError:
        return None


def _strip_csv_suffix(name: str) -> str:
    text = (name or "").strip()
    if text.lower().endswith(".csv"):
        return text[:-4]
    return text


def chunk_search_key(file_prefix: str) -> str:
    """Stem tanpa huruf retry, supaya report lama dengan link tetap ketemu."""
    return _strip_csv_suffix(get_base_filename(f"{_strip_csv_suffix(file_prefix)}.csv"))


def row_matches_chunk(filename_text: str, file_prefix: str) -> bool:
    """True jika baris APEX milik chunk ini, termasuk nama retry sebelumnya."""
    if not file_prefix:
        return False
    text = _strip_csv_suffix(filename_text)
    prefix = _strip_csv_suffix(file_prefix)
    if row_is_current(filename_text, file_prefix):
        return True
    base = chunk_search_key(prefix)
    if text == base:
        return True
    if text.startswith(base):
        rest = text[len(base):]
        return bool(re.fullmatch(r"[a-zA-Z]+(?:_\d+)?|_\d+", rest))
    return False


def row_is_current(filename_text: str, file_prefix: str) -> bool:
    """True jika baris ini nama upload yang sedang dipanen, plus suffix report id."""
    if not file_prefix:
        return False
    text = _strip_csv_suffix(filename_text)
    prefix = _strip_csv_suffix(file_prefix)
    return text == prefix or text.startswith(prefix + "_")


def _click_report_link(driver, link, filename_text: str):
    """Klik tautan download satu baris. None kalau halaman Bad Request."""
    href = link.get_attribute("href") or ""
    actual_filename = filename_text
    if "p_fn=" in href:
        actual_filename = unquote(href.split("p_fn=")[-1])
        actual_filename = re.sub(r"(\.csv).*", r"\1", actual_filename, flags=re.I)

    link.click()
    time.sleep(3)

    if "Bad Request" in driver.page_source:
        driver.back()
        time.sleep(5)
        return None

    print(f"✅ Tautan download diklik: {actual_filename}")
    return actual_filename


def _row_created_age(row) -> float:
    """Umur report baris ini dalam detik, atau None kalau tidak terbaca."""
    try:
        cell = row.find_element(By.XPATH, './/td[contains(@headers,"CREATED_DATE")]')
    except NoSuchElementException:
        return None

    created = parse_apex_created_date(cell.text.strip())
    if not created:
        return None

    return (datetime.now() - created).total_seconds()


def click_download_link(
    driver,
    file_prefix: str = None,
    customer_id: str = None,
    start_fmt: str = None,
    end_fmt: str = None,
    deadline_ts: float = None,
    max_no_data_rounds: int = 3,
    max_report_age: float = None,
    max_api_error_rounds: int = 1,
    wait_while_processing: bool = True,
) -> str:
    print(f"Menunggu link download {file_prefix} siap...")
    wait = WebDriverWait(driver, 30)
    TABLE_ROW = "table.a-IRR-table tbody tr td"
    NO_DATA   = "div.a-IRR-noDataMsg"

    if file_prefix:
        # Cari stem tanpa huruf retry agar report sukses dari upload sebelumnya
        # (sebelum file di-rename) masih terlihat di hasil search APEX.
        search_key = chunk_search_key(file_prefix)
    elif customer_id and start_fmt and end_fmt:
        search_key = f"_{customer_id}_{start_fmt}_{end_fmt}_"
    else:
        raise ValueError("Harus isi file_prefix ATAU customer_id + tanggal")

    no_data_rounds = 0
    wait_notices = 0
    api_error_rounds = 0

    while True:
        # ⏱️ cek deadline global
        if deadline_ts and time.time() > deadline_ts:
            raise TimeoutError("Global download deadline tercapai")

        search_field = driver.find_element(By.ID, "Status History SLA_search_field")
        search_field.clear()
        search_field.send_keys(search_key)
        time.sleep(2)
        driver.find_element(By.ID, "Status History SLA_search_button").click()
        time.sleep(2)

        try:
            wait.until(EC.any_of(
                EC.presence_of_element_located((By.CSS_SELECTOR, TABLE_ROW)),
                EC.presence_of_element_located((By.CSS_SELECTOR, NO_DATA))
            ))
        except TimeoutException:
            continue

        # 👉 DETEKSI NO DATA
        if driver.find_elements(By.CSS_SELECTOR, NO_DATA):
            no_data_rounds += 1

            # "No data found" = barisnya tidak terdaftar di host ini sama sekali.
            # Beda dengan report yang masih diproses (barisnya ada, link belum
            # muncul) — kasus itu ditangani loop di bawah sampai deadline.
            # Menunggu lama di sini tidak akan mengubah apa pun, jadi cukup cek
            # beberapa kali untuk menutupi jeda pendaftaran setelah upload.
            if max_no_data_rounds and no_data_rounds >= max_no_data_rounds:
                raise LookupError(
                    f"Report '{search_key}' tidak terdaftar di host ini "
                    f"setelah {no_data_rounds} kali cek"
                )

            print(f"No data found untuk: {search_key} ({no_data_rounds}/{max_no_data_rounds})")
            time.sleep(10)
            driver.refresh()
            continue

        rows = driver.find_elements(By.CSS_SELECTOR, "table.a-IRR-table tbody tr")

        # Umur hanya dari baris NAMA SAAT INI. Report retry lama yang 500
        # diabaikan (kecuali punya link download — itu recovery).
        pending_ages = []
        unknown_age = False
        current_seen = False
        current_on_process = False
        current_failed_text = ""
        saw_older_row = False
        older_link = None
        older_filename = ""

        for row in rows:
            try:
                tds = row.find_elements(By.TAG_NAME, "td")
                if not tds:
                    continue

                filename_cell = row.find_element(
                    By.XPATH, './/td[contains(@headers,"FILENAME")]'
                )
                filename_text = filename_cell.text.strip()

                if file_prefix:
                    if not row_matches_chunk(filename_text, file_prefix):
                        continue
                    is_current = row_is_current(filename_text, file_prefix)
                else:
                    if not filename_text.startswith(search_key):
                        continue
                    is_current = True

                error_cell = row.find_element(By.XPATH, './td[@headers="ERROR"]')
                error_text = error_cell.text.strip()

                download_cell = row.find_element(
                    By.XPATH, './/td[contains(@headers,"DOWNLOAD")]'
                )
                links = download_cell.find_elements(By.TAG_NAME, "a")

                if error_text and error_text != "-" and links:
                    print(f"API error ({error_text}) tapi link tersedia, lanjut download")

                if links:
                    if is_current:
                        downloaded = _click_report_link(driver, links[0], filename_text)
                        if downloaded:
                            return downloaded
                        continue
                    if older_link is None:
                        older_link = links[0]
                        older_filename = filename_text
                    continue

                if not is_current:
                    saw_older_row = True
                    continue

                current_seen = True
                has_error = bool(error_text and error_text != "-")
                age = _row_created_age(row)
                if age is None:
                    unknown_age = True
                else:
                    pending_ages.append(age)
                if has_error and is_hard_api_error(error_text):
                    current_failed_text = error_text
                else:
                    current_on_process = True

            except StaleElementReferenceException:
                older_link = None
                break

        if older_link is not None:
            print(f"Memakai report lama: {older_filename}")
            downloaded = _click_report_link(driver, older_link, older_filename)
            if downloaded:
                return downloaded

        # Report yang dibuat jauh sebelum bot mulai menunggu tidak boleh dapat
        # jatah deadline penuh lagi: kalau yang PALING BARU pun sudah lewat
        # batas umur, antrian server-nya memang macet, bukan sekadar lambat.
        if max_report_age and pending_ages and not unknown_age:
            youngest = min(pending_ages)
            if youngest > max_report_age:
                raise StaleReportError(
                    f"Report '{file_prefix or search_key}' sudah {youngest / 60:.0f} menit sejak dibuat "
                    f"dan belum selesai (batas {max_report_age / 60:.0f} menit)"
                )

        still_waiting = current_on_process or current_failed_text or (
            not current_seen and saw_older_row
        )
        if still_waiting:
            wait_notices += 1
            if current_failed_text:
                api_error_rounds += 1
                if max_api_error_rounds and api_error_rounds >= max_api_error_rounds:
                    raise HostApiError(
                        f"API error ({current_failed_text}) tanpa link untuk "
                        f"{file_prefix or search_key} setelah {api_error_rounds} kali cek"
                    )
            else:
                api_error_rounds = 0
                if not wait_while_processing:
                    raise PendingReportError(
                        f"Report {file_prefix or search_key} masih diproses"
                    )
            if wait_notices == 1 or wait_notices % 30 == 0:
                if current_failed_text:
                    print(
                        f"API error ({current_failed_text}) tanpa link untuk "
                        f"{file_prefix or search_key}; upload ulang"
                    )
                elif current_on_process:
                    print(f"Report {file_prefix or search_key} masih diproses; menunggu")
                else:
                    print(
                        f"Report {file_prefix or search_key} belum muncul; "
                        "menunggu pendaftaran (retry lama diabaikan)"
                    )
            time.sleep(10)
            driver.refresh()
            continue

        if not current_seen:
            no_data_rounds += 1
            if max_no_data_rounds and no_data_rounds >= max_no_data_rounds:
                raise LookupError(
                    f"Report '{file_prefix or search_key}' tidak terdaftar di host ini "
                    f"setelah {no_data_rounds} kali cek"
                )
            print(
                f"No data found untuk: {file_prefix or search_key} "
                f"({no_data_rounds}/{max_no_data_rounds})"
            )

        time.sleep(10)
        driver.refresh()


def wait_for_download(download_dir: str, base_file_name: str, timeout: int = 90, target_filename=None) -> str:
    print("Menunggu file selesai diunduh...")
    polling_interval = 2
    elapsed = 0

    while elapsed < timeout:
        for fname in os.listdir(download_dir):
            if target_filename:
                if fname != target_filename:
                    continue
            else:
                if not fname.startswith(base_file_name) or not fname.endswith(".csv"):
                    continue
                if fname.endswith(".crdownload"):
                    continue

            full_path = os.path.join(download_dir, fname)
            if os.path.isfile(full_path) and os.path.getsize(full_path) > 0:
                crdownload_path = full_path + ".crdownload"
                if not os.path.exists(crdownload_path):
                    print(f"File berhasil diunduh: {full_path} ({os.path.getsize(full_path)} bytes)")
                    return full_path

        time.sleep(polling_interval)
        elapsed += polling_interval

    print("File tidak ditemukan atau belum selesai dalam batas waktu.")
    return ""


def is_server_unhealthy(failed_count: int, total_count: int, threshold: float = 0.51,
                        min_sample: int = 1) -> bool:
    """Server dianggap bermasalah kalau porsi kegagalan NYATA melewati ambang.

    ``min_sample`` mencegah vonis dari sampel kecil: 1 file gagal dari 1 file
    yang tersisa dulu dihitung 100% walaupun belasan file lain di host yang
    sama sukses.
    """
    if total_count == 0 or total_count < min_sample:
        return False
    return (failed_count / total_count) >= threshold

def count_lines(file_path: Path) -> int:
    """Hitung jumlah baris file CSV dengan fallback encoding."""
    file_path = Path(file_path)
    for enc in ("utf-8", "latin-1", "cp1252"):
        try:
            with open(file_path, "r", encoding=enc, errors="replace") as f:
                return sum(1 for _ in f)
        except Exception:
            continue
    raise ValueError(f"Gagal membaca file {file_path} dengan encoding umum (utf-8/latin-1/cp1252)")

def validate_uploaded_vs_downloaded(upload_file, download_file) -> bool:
    """
    Validasi apakah jumlah baris file download sesuai dengan file upload.
    Syarat: jumlah baris download - 1 (header) == jumlah baris upload
    """
    upload_file = Path(upload_file)      
    download_file = Path(download_file)  

    try:
        upload_rows = count_lines(upload_file) 
        download_rows = count_lines(download_file) - 1

        if download_rows == upload_rows:
            print(f"✅ Validasi OK: {download_file.name} cocok dengan {upload_file.name}")
            return True
        else:
            print(f"❌ Validasi GAGAL: {download_file.name} ({download_rows}) != {upload_file.name} ({upload_rows})")
            return False

    except Exception as e:
        print(f"⚠️ Error validasi {upload_file} vs {download_file}: {e}")
        return False
