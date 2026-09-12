import os
import time
import requests
import re
from datetime import datetime, timedelta
from urllib.parse import unquote
from selenium import webdriver
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.common.exceptions import NoSuchElementException, StaleElementReferenceException, TimeoutException
from pathlib import Path
from config import load_app_config

success = False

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


def upload_all_csv_in_folder(driver, full_file_path: Path, timeout=5*60, max_retry=5, logger=None) -> bool:
    """Wrapper bool untuk pemanggil lama."""
    status, _ = upload_csv_file(driver, full_file_path, timeout=timeout,
                                max_retry=max_retry, logger=logger)
    return status == UPLOAD_OK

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
    max_report_age: float = None
) -> str:
    print(f"Menunggu link download {file_prefix} siap...")
    wait = WebDriverWait(driver, 30)
    TABLE_ROW = "table.a-IRR-table tbody tr td"
    NO_DATA   = "div.a-IRR-noDataMsg"

    if file_prefix:
        search_key = file_prefix
    elif customer_id and start_fmt and end_fmt:
        search_key = f"_{customer_id}_{start_fmt}_{end_fmt}_"
    else:
        raise ValueError("Harus isi file_prefix ATAU customer_id + tanggal")

    no_data_rounds = 0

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

        # Umur report (dari kolom Created Date) untuk baris yang cocok tapi
        # belum punya link. Dipakai menilai apakah report-nya sudah basi.
        pending_ages = []
        unknown_age = False

        for row in rows:
            try:
                tds = row.find_elements(By.TAG_NAME, "td")
                if not tds:
                    continue

                filename_cell = row.find_element(
                    By.XPATH, './/td[contains(@headers,"FILENAME")]'
                )
                filename_text = filename_cell.text.strip()

                if not filename_text.startswith(file_prefix):
                    continue

                error_cell = row.find_element(By.XPATH, './td[@headers="ERROR"]')
                error_text = error_cell.text.strip()

                download_cell = row.find_element(
                    By.XPATH, './/td[contains(@headers,"DOWNLOAD")]'
                )
                links = download_cell.find_elements(By.TAG_NAME, "a")

                # --- CEK ERROR ---
                if error_text and error_text != "-":
                    if any(x in error_text for x in ["500", "502", "Try Again"]):
                        if not links:
                            raise Exception(
                                f"API error ({error_text}) dan tidak ada link download"
                            )
                        else:
                            print(f"API error ({error_text}) tapi link tersedia, lanjut download")

                # --- VALIDASI LINK ---
                if not links:
                    age = _row_created_age(row)
                    if age is None:
                        unknown_age = True
                    else:
                        pending_ages.append(age)
                    continue

                link = links[0]
                href = link.get_attribute("href")

                actual_filename = filename_text
                if "p_fn=" in href:
                    actual_filename = unquote(href.split("p_fn=")[-1])
                    actual_filename = re.sub(r"(\.csv).*", r"\1", actual_filename, flags=re.I)

                link.click()
                time.sleep(3)

                if "Bad Request" in driver.page_source:
                    driver.back()
                    time.sleep(5)
                    continue

                print(f"✅ Tautan download diklik: {actual_filename}")
                return actual_filename

            except StaleElementReferenceException:
                break

        # Report yang dibuat jauh sebelum bot mulai menunggu tidak boleh dapat
        # jatah deadline penuh lagi: kalau yang PALING BARU pun sudah lewat
        # batas umur, antrian server-nya memang macet, bukan sekadar lambat.
        if max_report_age and pending_ages and not unknown_age:
            youngest = min(pending_ages)
            if youngest > max_report_age:
                raise StaleReportError(
                    f"Report '{search_key}' sudah {youngest / 60:.0f} menit sejak dibuat "
                    f"dan belum selesai (batas {max_report_age / 60:.0f} menit)"
                )

        time.sleep(10)
        driver.refresh()

def click_download_link_with_session(
    driver, 
    file_prefix: str = None, 
    customer_id: str = None, 
    start_fmt: str = None, 
    end_fmt: str = None, 
    save_dir: str = "./downloads"
):
    print("Menunggu link download siap...")

    if file_prefix:
        search_key = file_prefix
    elif customer_id and start_fmt and end_fmt:
        partial_key = f"_{customer_id}_{start_fmt}_{end_fmt}_"
        search_key = partial_key
    else:
        raise ValueError("Harus isi file_prefix ATAU customer_id + tanggal")

    partial_key = f"_{customer_id}_{start_fmt}_{end_fmt}_" if customer_id else None

    # Pastikan folder download ada
    os.makedirs(save_dir, exist_ok=True)

    while True:
        try:
            search_field = WebDriverWait(driver, 60).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, 'input[id="Status History SLA_search_field"]'))
            )
            search_field.clear()
            search_field.send_keys(search_key)
        except Exception as e:
            print(f"[!] Gagal menemukan search field: {e}")
            return None

        driver.find_element(By.ID, "Status History SLA_search_button").click()
        time.sleep(2)

        rows = driver.find_elements(By.CSS_SELECTOR, "table.a-IRR-table tbody tr")
        for row in rows:
            try:
                filename_cell = row.find_element(By.XPATH, './td[@headers="FILENAME"]')
                filename_text = filename_cell.text.strip()

                if file_prefix and filename_text.startswith(file_prefix):
                    matched = True
                elif partial_key and partial_key in filename_text:
                    matched = True
                else:
                    matched = False

                if not matched:
                    continue

                # Cek error
                error_cell = row.find_element(By.XPATH, './td[@headers="ERROR"]')
                error_text = error_cell.text.strip()
                if error_text and error_text != "-":
                    if any(x in error_text for x in ["500", "502", "Try Again"]):
                        raise Exception(f"Proses dihentikan karena error kritikal: {error_text}")

                # Ambil link download
                download_cell = row.find_element(By.XPATH, './td[@headers="DOWNLOAD"]')
                try:
                    link = download_cell.find_element(By.TAG_NAME, "a")
                    href = link.get_attribute("href")

                    if not href or "p_fn=" not in href:
                        continue

                    # Ambil nama file asli (tanpa suffix)
                    actual_filename = unquote(href.split("p_fn=")[-1])

                    # buang apapun setelah .csv
                    match = re.match(r"^(.*?\.csv)", actual_filename, re.IGNORECASE)
                    if match:
                        actual_filename = match.group(1)

                    # Tambahkan suffix ~CCC24 hanya di query
                    base_url = href.split("p_fn=")[0]
                    modified_href = f"{base_url}p_fn={actual_filename}~CCC24"

                    # Simpan file dengan nama asli
                    local_path = os.path.join(save_dir, actual_filename)
                    print(f"⬇️ Mengunduh: {modified_href}")
                    resp = requests.get(modified_href, stream=True, verify=False)  
                    resp.raise_for_status()

                    with open(local_path, "wb") as f:
                        for chunk in resp.iter_content(chunk_size=8192):
                            f.write(chunk)

                    print(f"✅ File tersimpan: {local_path}")
                    return local_path
                except StaleElementReferenceException:
                    break

            except (NoSuchElementException, StaleElementReferenceException):
                continue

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

def isi_tanggal_awal_akhir(driver, tanggal_awal: str, tanggal_akhir: str):
    for field_id, value in [("P45_DATE1", tanggal_awal), ("P45_DATE2", tanggal_akhir)]:
        elem = driver.find_element(By.ID, field_id)
        elem.clear()
        elem.send_keys(value)

def fill_form_request(driver, customer_id: str, tanggal_awal: str, tanggal_akhir: str, retries: int = 5):
    for attempt in range(retries):
        try:
            try:
                input_cust = driver.find_element(By.ID, "P45_CUST")
                if customer_id.startswith("8"):
                    driver.find_element(By.ID, "P45_NA").send_keys(Keys.ARROW_UP)
                    time.sleep(2)
            except NoSuchElementException:
                print("Form belum muncul, mencoba shortcut + refresh...")
                driver.find_element(By.ID, "P45_PARAM_TYPE").send_keys(Keys.ARROW_DOWN)
                time.sleep(2)
                if customer_id.startswith("8"):
                    driver.find_element(By.ID, "P45_NA").send_keys(Keys.ARROW_UP)
                    time.sleep(2)
                driver.find_element(By.ID, "P45_PARAM_TYPE").send_keys(Keys.ARROW_DOWN)
                driver.refresh()
                time.sleep(3)
                input_cust = driver.find_element(By.ID, "P45_CUST")

            input_cust.clear()
            input_cust.send_keys(customer_id)
            time.sleep(1)
            input_cust.send_keys(Keys.ARROW_DOWN)
            input_cust.send_keys(Keys.ENTER)

            isi_tanggal_awal_akhir(driver, tanggal_awal, tanggal_akhir)
            driver.find_element(By.ID, "B49858870221701936").click()
            time.sleep(5)
            driver.refresh()
            return
        except Exception as e:
            print(f"Percobaan ke-{attempt+1} gagal isi form: {e}")
            time.sleep(2)
            driver.refresh()
    raise Exception("Gagal mengisi form request data setelah 5 kali percobaan")

def generate_date_ranges(tgl_awal_str: str, tgl_akhir_str: str, format: str = "%d-%b-%Y", max_range: int = 5):
    tgl_awal = datetime.strptime(tgl_awal_str, format)
    tgl_akhir = datetime.strptime(tgl_akhir_str, format)
    ranges = []

    while tgl_awal <= tgl_akhir:
        tgl_end = min(tgl_awal + timedelta(days=max_range - 1), tgl_akhir)
        ranges.append((
            tgl_awal.strftime(format),
            tgl_end.strftime(format)
        ))
        tgl_awal = tgl_end + timedelta(days=1)

    return ranges

def get_tanggal_awal(file_referensi: str, format: str = "%d-%b-%Y"):
    fallback = datetime.today() - timedelta(days=1)
    
    if os.path.exists(file_referensi):
        mtime = datetime.fromtimestamp(os.path.getmtime(file_referensi))

        # Kalau file dimodifikasi hari ini atau lebih baru dari fallback, pakai fallback
        if mtime.date() >= fallback.date():
            return fallback.strftime(format)
        
        return mtime.strftime(format)

    return fallback.strftime(format)

def process_apex_upload_and_request(file_name, base_file_name, file_path, download_dir, list_customer_ids):
    cfg = load_app_config()
    apex_hosts = cfg.apex_hosts
    username = cfg.apex_username
    password = cfg.apex_password

    list_customer = [
        {
            "customer_id": cust["customer_id"],
            "include_today": cust.get("include_today", False)
        }
        for cust in list_customer_ids
    ]
    archive_file = os.getenv("BOT_APEX_ARCHIVE_FILE", "")

    tanggal_awal = get_tanggal_awal(archive_file) if archive_file else None
    if not tanggal_awal:
        print("Tidak dapat menentukan tanggal awal, menggunakan kemarin.")
        tanggal_awal = (datetime.today() - timedelta(days=1)).strftime("%d-%b-%Y")
    today_str = datetime.today().strftime("%d-%b-%Y")
    yesterday_str = (datetime.today() - timedelta(days=1)).strftime("%d-%b-%Y")

    for host in apex_hosts:
        print(f"Mencoba koneksi ke APEX host: {host}")
        apex_url_upload = f"https://dash-{host}.jne.co.id/apex/f?p=105:45:10414135546195:::::"
        apex_url_request = f"https://dash-{host}.jne.co.id/apex/f?p=105:45:10414135546195::NO::P45_PARAM_TYPE:P"

        driver = start_driver(download_dir)
        request_info = []
        try:
            login_to_apex(driver, apex_url_upload, username, password)
            print(rf"{file_path} with {file_name} akan diunggah ke APEX...")
            upload_file(driver, file_path, file_name)

            # klik tombol History
            tombol_history = driver.find_element(By.ID, "B49871477158701971")
            tombol_history.click()
            time.sleep(2)

            downloaded_filename = click_download_link(driver, file_prefix=file_name)
            downloaded_file = wait_for_download(download_dir, base_file_name, target_filename=downloaded_filename)

            if not downloaded_file:
                print("File upload tidak berhasil, lanjut host berikutnya.")
                driver.quit()
                continue

            print("Upload dan download sukses.")

            login_to_apex(driver, apex_url_upload, username, password)

            for cust in list_customer:
                customer_id = cust["customer_id"]
                include_today = cust["include_today"]

                tanggal_akhir = today_str if include_today else yesterday_str
                date_ranges = generate_date_ranges(tanggal_awal, tanggal_akhir)

                for start, end in date_ranges:
                    try:
                        fill_form_request(driver, customer_id, start, end)
                        request_info.append((
                            customer_id,
                            datetime.strptime(start, "%d-%b-%Y").strftime("%y%m%d"),
                            datetime.strptime(end, "%d-%b-%Y").strftime("%y%m%d"),
                        ))
                    except Exception as e:
                        print(f"Request gagal {customer_id} ({start}-{end}): {e}")

            
            # klik tombol History
            tombol_history = driver.find_element(By.ID, "B49871477158701971")
            tombol_history.click()
            time.sleep(2)

            for customer_id, start_fmt, end_fmt in request_info:
                try:
                    filename = click_download_link(driver, customer_id=customer_id, start_fmt=start_fmt, end_fmt=end_fmt)
                    wait_for_download(download_dir, base_file_name, target_filename=filename)
                    driver.refresh()
                except Exception as e:
                    print(f"Download gagal {customer_id} ({start_fmt}-{end_fmt}): {e}")

            print("Semua proses APEX berhasil.")
            return True

        except Exception as e:
            print(f"Error di host {host}: {e}")
            continue

        finally:
            driver.quit()
            print("Browser ditutup.")

    return False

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