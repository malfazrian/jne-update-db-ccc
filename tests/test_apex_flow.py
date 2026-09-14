"""Tes penyesuaian dengan perilaku server APEX saat ini: verifikasi login,
pemisahan kuota report dari kegagalan nyata, dan deteksi report yang tidak
terdaftar di sebuah host."""

import pytest
from selenium.common.exceptions import NoSuchElementException

from apex_ops import (
    LoginError,
    click_download_link,
    is_quota_message,
    is_server_unhealthy,
    login_to_apex,
)
from apex_query import (
    all_input_files_downloaded,
    files_uploaded_to_host,
    pending_files,
    upload_with_quota_wait,
)
from apex_ops import UPLOAD_OK, UPLOAD_QUOTA, UPLOAD_FAIL
from file_ops import get_tracker_value, update_tracker


@pytest.mark.parametrize("failure", ["stale", "timeout", "api", "empty", "upload"])
def test_flow_reuploads_with_new_name(monkeypatch, tmp_path, failure):
    import apex_query as q
    from types import SimpleNamespace
    source = tmp_path / "source.csv"
    source.write_text("AWB\n123\n", encoding="utf-8")
    upload = tmp_path / "upload"
    downloads = tmp_path / "downloads"
    tracker = tmp_path / "tracker"
    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(
        apex_hosts=["ccc02"], apex_username="test", apex_password="test"))
    monkeypatch.setattr(q, "extract_awb_from_csv", lambda _: {"123"})
    def split(*args, **kwargs):
        (upload / "chunk_123.csv").write_text("'123\n", encoding="utf-8")
    monkeypatch.setattr(q, "split_csv_file", split)
    closed = []
    monkeypatch.setattr(q, "start_driver", lambda **kw: SimpleNamespace(quit=lambda: closed.append(True)))
    monkeypatch.setattr(q, "login_to_apex", lambda *a, **kw: None)
    monkeypatch.setattr(q.time, "sleep", lambda _: None)
    uploads, harvests = [], []
    def send(driver, file):
        uploads.append(file.name)
        return (q.UPLOAD_FAIL if failure == "upload" and len(uploads) == 1 else q.UPLOAD_OK, "")
    monkeypatch.setattr(q, "upload_with_quota_wait", send)
    def harvest(driver, host, file, tracker_path, download_dir):
        harvests.append(file.name)
        if len(harvests) == 1 and failure != "upload":
            if failure == "empty":
                return False
            raise {"stale": q.StaleReportError, "timeout": TimeoutError, "api": RuntimeError}[failure]("failed")
        update_tracker(tracker_path, file.name, downloaded=True)
        return True
    monkeypatch.setattr(q, "_harvest_report", harvest)
    monkeypatch.setattr(q, "merge_csv_files", lambda *a, **kw: "result.csv")
    assert q.upload_apex(source, upload_dir=upload, download_dir=downloads,
                         tracker_dir=tracker, merged_dir=tmp_path / "merged") == "result.csv"
    assert uploads == ["chunk_123.csv", "chunk_123a.csv"]
    assert harvests[-1] == "chunk_123a.csv"
    assert closed == [True]


def test_retry_limit_and_partial_folder_survive_rename(tmp_path):
    import apex_query as q
    file = tmp_path / "chunk_123.csv"
    file.write_text("'123\n", encoding="utf-8")
    tracker = tmp_path / "tracker.csv"
    partial = q.get_partial_download_dir(tmp_path / "downloads", file)
    counts = {}
    for _ in range(q.MAX_FILE_RETRIES):
        file = q.prepare_reupload(file, tracker, counts)
        assert q.get_partial_download_dir(tmp_path / "downloads", file) == partial
    with pytest.raises(RuntimeError, match="retry exhausted"):
        q.prepare_reupload(file, tracker, counts)


class FakeElement:
    def __init__(self, text=""):
        self.text = text

    def clear(self):
        pass

    def send_keys(self, value):
        pass

    def click(self):
        pass


class FakeLoginDriver:
    """Driver palsu: `upload_form_appears` menentukan login sukses atau tidak."""

    def __init__(self, upload_form_appears, notification=""):
        self.upload_form_appears = upload_form_appears
        self.notification = notification

    def get(self, url):
        pass

    def find_element(self, by, value):
        if value == "P45_BLOB_CONTENT" and not self.upload_form_appears:
            raise NoSuchElementException("P45_BLOB_CONTENT")
        return FakeElement()

    def find_elements(self, by, value):
        if value == "P45_BLOB_CONTENT":
            return [FakeElement()] if self.upload_form_appears else []
        if value == "notification-message" and self.notification:
            return [FakeElement(self.notification)]
        if value == "p_t01":
            return [] if self.upload_form_appears else [FakeElement()]
        return []


class FakeNoDataDriver:
    """Halaman history yang selalu membalas 'No data found'."""

    def __init__(self):
        self.refresh_count = 0

    def find_element(self, by, value):
        if value == "div.a-IRR-noDataMsg":
            return FakeElement()
        if value.startswith("Status History SLA_"):
            return FakeElement()
        raise NoSuchElementException(value)

    def find_elements(self, by, value):
        if value == "div.a-IRR-noDataMsg":
            return [FakeElement()]
        return []

    def refresh(self):
        self.refresh_count += 1


def test_login_rejected_raises_immediately():
    # host yang bermasalah membalas "Invalid Login Credentials" walau kredensial benar
    driver = FakeLoginDriver(upload_form_appears=False,
                             notification="Invalid Login Credentials")

    with pytest.raises(LoginError, match="Invalid Login Credentials"):
        login_to_apex(driver, "https://dash-ccc01.jne.co.id/apex/f?p=105:45",
                      "user", "pass", timeout=0)


def test_login_success_when_upload_form_present():
    login_to_apex(FakeLoginDriver(upload_form_appears=True),
                  "https://dash-ccc04.jne.co.id/apex/f?p=105:45",
                  "user", "pass", timeout=0)


def test_login_skipped_when_session_still_alive(capsys):
    # Sesi masih hidup: form upload langsung ada, form login tidak ada.
    # Kalau tetap dipaksa isi p_t01, driver akan error.
    login_to_apex(FakeLoginDriver(upload_form_appears=True),
                  "https://dash-ccc04.jne.co.id/apex/f?p=105:45",
                  "user", "pass", timeout=0)

    assert "Login ke sistem" not in capsys.readouterr().out


def test_quota_message_is_not_server_failure():
    assert is_quota_message(
        "1 error has occurred\n"
        "ORA-20900: Penarikan report sudah maksimum, silahkan coba sesaat lagi."
    )
    assert not is_quota_message("ORA-01017: invalid username/password")
    assert not is_quota_message("")


def test_one_stubborn_file_does_not_condemn_server():
    # 13 dari 14 file sukses, sisa 1 file gagal di putaran berikutnya
    assert not is_server_unhealthy(failed_count=1, total_count=1, min_sample=4)
    assert not is_server_unhealthy(failed_count=1, total_count=14, min_sample=4)


def test_real_server_failure_still_detected():
    assert is_server_unhealthy(failed_count=12, total_count=14, min_sample=4)
    assert is_server_unhealthy(failed_count=4, total_count=4, min_sample=4)


def test_no_data_stops_instead_of_waiting_until_deadline(monkeypatch, tmp_path):
    driver = FakeNoDataDriver()
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)

    with pytest.raises(LookupError, match="tidak terdaftar"):
        click_download_link(driver, file_prefix="chunk 1_111", max_no_data_rounds=3)

    # berhenti setelah beberapa kali cek, bukan menunggu sampai deadline
    assert driver.refresh_count == 2


def test_quota_retries_on_same_host(monkeypatch, tmp_path):
    file_path = tmp_path / "chunk 1_111.csv"
    file_path.write_text("'123\n", encoding="utf-8")
    results = [(UPLOAD_QUOTA, "ORA-20900"), (UPLOAD_QUOTA, "ORA-20900"), (UPLOAD_OK, "")]
    calls = []

    monkeypatch.setattr("apex_query.upload_csv_file",
                        lambda driver, path: calls.append(path) or results.pop(0))

    status, _ = upload_with_quota_wait(None, file_path, wait_seconds=0,
                                       max_wait_rounds=5, sleeper=lambda _: None)

    assert status == UPLOAD_OK
    assert len(calls) == 3


def test_quota_gives_up_after_max_wait_rounds(monkeypatch, tmp_path):
    file_path = tmp_path / "chunk 1_111.csv"
    file_path.write_text("'123\n", encoding="utf-8")
    calls = []

    monkeypatch.setattr("apex_query.upload_csv_file",
                        lambda driver, path: calls.append(path) or (UPLOAD_QUOTA, "ORA-20900"))

    status, _ = upload_with_quota_wait(None, file_path, wait_seconds=0,
                                       max_wait_rounds=2, sleeper=lambda _: None)

    assert status == UPLOAD_QUOTA
    assert len(calls) == 3  # percobaan awal + 2 kali tunggu


def test_hard_failure_returns_immediately(monkeypatch, tmp_path):
    file_path = tmp_path / "chunk 1_111.csv"
    file_path.write_text("'123\n", encoding="utf-8")
    calls = []

    monkeypatch.setattr("apex_query.upload_csv_file",
                        lambda driver, path: calls.append(path) or (UPLOAD_FAIL, "500"))

    status, _ = upload_with_quota_wait(None, file_path, wait_seconds=0,
                                       max_wait_rounds=5, sleeper=lambda _: None)

    assert status == UPLOAD_FAIL
    assert len(calls) == 1


def test_tracker_remembers_upload_host_and_harvests_only_its_files(tmp_path):
    upload_dir = tmp_path / "upload"
    upload_dir.mkdir()
    tracker_path = tmp_path / "status_tracker.csv"
    first = upload_dir / "chunk 1_111.csv"
    second = upload_dir / "chunk 2_222.csv"
    first.write_text("'111\n", encoding="utf-8")
    second.write_text("'222\n", encoding="utf-8")

    update_tracker(tracker_path, first.name, uploaded=True, uploaded_host="ccc01")
    update_tracker(tracker_path, second.name, uploaded=True, uploaded_host="ccc02")

    assert get_tracker_value(tracker_path, first.name, "uploaded_host") == "ccc01"
    assert files_uploaded_to_host(upload_dir, tracker_path, "ccc01") == [first]
    assert files_uploaded_to_host(upload_dir, tracker_path, "ccc02") == [second]


def test_downloaded_files_are_not_uploaded_or_harvested_again(tmp_path):
    upload_dir = tmp_path / "upload"
    upload_dir.mkdir()
    tracker_path = tmp_path / "status_tracker.csv"
    done = upload_dir / "chunk 1_111.csv"
    waiting = upload_dir / "chunk 2_222.csv"
    new = upload_dir / "chunk 3_333.csv"
    for file in (done, waiting, new):
        file.write_text("'123\n", encoding="utf-8")

    update_tracker(
        tracker_path, done.name, uploaded=True,
        uploaded_host="ccc01", downloaded=True
    )
    update_tracker(
        tracker_path, waiting.name, uploaded=True,
        uploaded_host="ccc01", downloaded=False
    )

    assert pending_files(upload_dir, tracker_path, "uploaded") == [new]
    assert files_uploaded_to_host(upload_dir, tracker_path, "ccc01") == [waiting]
    assert not all_input_files_downloaded(upload_dir, tracker_path)

    update_tracker(tracker_path, waiting.name, downloaded=True)
    update_tracker(
        tracker_path, new.name, uploaded=True,
        uploaded_host="ccc02", downloaded=True
    )
    assert all_input_files_downloaded(upload_dir, tracker_path)
