"""Tes penyesuaian dengan perilaku server APEX saat ini: verifikasi login,
pemisahan kuota report dari kegagalan nyata, dan deteksi report yang tidak
terdaftar di sebuah host."""

import pytest
from selenium.common.exceptions import NoSuchElementException

from apex_ops import (
    LoginError,
    PendingReportError,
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
from file_ops import get_base_filename, get_tracker_value, is_already_done, update_tracker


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
    def harvest(driver, host, file, tracker_path, download_dir, **kwargs):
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
    file = q.prepare_reupload(file, tracker, counts)
    assert counts[get_base_filename("chunk_123.csv")] == 1
    assert q.get_partial_download_dir(tmp_path / "downloads", file) == partial


def test_pending_report_keeps_waiting_without_rename(monkeypatch, tmp_path):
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
    monkeypatch.setattr(q, "start_driver", lambda **kw: SimpleNamespace(quit=lambda: None))
    monkeypatch.setattr(q, "login_to_apex", lambda *a, **kw: None)
    monkeypatch.setattr(q.time, "sleep", lambda _: None)
    uploads, harvests = [], []
    monkeypatch.setattr(q, "upload_with_quota_wait", lambda driver, file:
                        (uploads.append(file.name) or q.UPLOAD_OK, ""))
    def harvest(driver, host, file, tracker_path, download_dir, **kwargs):
        harvests.append(file.name)
        if len(harvests) == 1:
            raise PendingReportError("masih diproses")
        update_tracker(tracker_path, file.name, downloaded=True)
        return True
    monkeypatch.setattr(q, "_harvest_report", harvest)
    monkeypatch.setattr(q, "merge_csv_files", lambda *a, **kw: "result.csv")
    assert q.upload_apex(source, upload_dir=upload, download_dir=downloads,
                         tracker_dir=tracker, merged_dir=tmp_path / "merged") == "result.csv"
    assert uploads == ["chunk_123.csv"]
    assert harvests == ["chunk_123.csv", "chunk_123.csv"]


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


def test_retry_suffix_still_counts_as_uploaded_for_waiting_reports(tmp_path):
    upload_dir = tmp_path / "upload"
    upload_dir.mkdir()
    tracker_path = tmp_path / "status_tracker.csv"
    waiting = upload_dir / "chunk 1_111a.csv"
    waiting.write_text("'123\n", encoding="utf-8")
    update_tracker(
        tracker_path, "chunk 1_111.csv", uploaded=True,
        uploaded_host="ccc01", downloaded=False
    )

    assert is_already_done(tracker_path, waiting.name, "uploaded")
    assert pending_files(upload_dir, tracker_path, "downloaded") == [waiting]
    assert files_uploaded_to_host(upload_dir, tracker_path, "ccc01") == [waiting]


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


def test_harvest_abandons_unhealthy_host_and_uploads_elsewhere(monkeypatch, tmp_path):
    import apex_query as q
    from types import SimpleNamespace

    source = tmp_path / "source.csv"
    source.write_text("AWB\n1\n2\n3\n4\n5\n6\n", encoding="utf-8")
    upload = tmp_path / "upload"
    downloads = tmp_path / "downloads"
    tracker = tmp_path / "tracker"
    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(
        apex_hosts=["ccc03", "ccc04"], apex_username="test", apex_password="test"))
    monkeypatch.setattr(q, "extract_awb_from_csv", lambda _: {str(i) for i in range(1, 7)})

    def split(*args, **kwargs):
        for i in range(1, 7):
            (upload / f"chunk_{i}.csv").write_text(f"'{i}\n", encoding="utf-8")

    monkeypatch.setattr(q, "split_csv_file", split)
    monkeypatch.setattr(q, "start_driver", lambda **kw: SimpleNamespace(quit=lambda: None))
    monkeypatch.setattr(q.time, "sleep", lambda _: None)

    current = {"host": None}
    uploads, harvests = [], []

    def login(driver, url, **kw):
        current["host"] = "ccc03" if "ccc03" in url else "ccc04"

    monkeypatch.setattr(q, "login_to_apex", login)
    monkeypatch.setattr(
        q, "upload_with_quota_wait",
        lambda driver, file: (uploads.append((current["host"], file.name)) or q.UPLOAD_OK, ""),
    )

    def harvest(driver, host, file, tracker_path, download_dir, **kwargs):
        harvests.append((host, file.name))
        if host == "ccc03":
            raise q.HostApiError("Error API 500")
        update_tracker(tracker_path, file.name, downloaded=True)
        return True

    monkeypatch.setattr(q, "_harvest_report", harvest)
    monkeypatch.setattr(q, "merge_csv_files", lambda *a, **kw: "result.csv")

    assert q.upload_apex(
        source, upload_dir=upload, download_dir=downloads,
        tracker_dir=tracker, merged_dir=tmp_path / "merged",
    ) == "result.csv"

    ccc03_harvests = [name for host, name in harvests if host == "ccc03"]
    ccc04_harvests = [name for host, name in harvests if host == "ccc04"]
    assert ccc03_harvests == [f"chunk_{i}.csv" for i in range(1, q.MIN_HEALTH_SAMPLE + 1)]
    assert ccc04_harvests
    assert any(host == "ccc04" for host, _ in uploads)


def test_harvest_marks_small_host_unhealthy_when_all_files_500(monkeypatch, tmp_path):
    import apex_query as q
    from types import SimpleNamespace

    source = tmp_path / "source.csv"
    source.write_text("AWB\n1\n2\n", encoding="utf-8")
    upload = tmp_path / "upload"
    downloads = tmp_path / "downloads"
    tracker = tmp_path / "tracker"
    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(
        apex_hosts=["ccc03", "ccc04"], apex_username="test", apex_password="test"))
    monkeypatch.setattr(q, "extract_awb_from_csv", lambda _: {"1", "2"})

    def split(*args, **kwargs):
        (upload / "chunk_1.csv").write_text("'1\n", encoding="utf-8")
        (upload / "chunk_2.csv").write_text("'2\n", encoding="utf-8")

    monkeypatch.setattr(q, "split_csv_file", split)
    monkeypatch.setattr(q, "start_driver", lambda **kw: SimpleNamespace(quit=lambda: None))
    monkeypatch.setattr(q.time, "sleep", lambda _: None)

    current = {"host": None}
    uploads, harvests = [], []

    def login(driver, url, **kw):
        current["host"] = "ccc03" if "ccc03" in url else "ccc04"

    monkeypatch.setattr(q, "login_to_apex", login)
    monkeypatch.setattr(
        q, "upload_with_quota_wait",
        lambda driver, file: (uploads.append((current["host"], file.name)) or q.UPLOAD_OK, ""),
    )

    def harvest(driver, host, file, tracker_path, download_dir, **kwargs):
        harvests.append((host, file.name))
        if host == "ccc03":
            raise q.HostApiError("Error API 500")
        update_tracker(tracker_path, file.name, downloaded=True)
        return True

    monkeypatch.setattr(q, "_harvest_report", harvest)
    monkeypatch.setattr(q, "merge_csv_files", lambda *a, **kw: "result.csv")

    assert q.upload_apex(
        source, upload_dir=upload, download_dir=downloads,
        tracker_dir=tracker, merged_dir=tmp_path / "merged",
    ) == "result.csv"

    assert [host for host, _ in harvests if host == "ccc03"] == ["ccc03", "ccc03"]
    assert any(host == "ccc04" for host, _ in uploads)
    assert any(host == "ccc04" for host, _ in harvests)


def test_quota_full_host_accepts_upload_after_harvest(monkeypatch, tmp_path):
    import apex_query as q
    from types import SimpleNamespace

    source = tmp_path / "source.csv"
    source.write_text("AWB\n1\n2\n3\n", encoding="utf-8")
    upload = tmp_path / "upload"
    downloads = tmp_path / "downloads"
    tracker = tmp_path / "tracker"
    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(
        apex_hosts=["ccc02"], apex_username="test", apex_password="test"))
    monkeypatch.setattr(q, "extract_awb_from_csv", lambda _: {"1", "2", "3"})

    def split(*args, **kwargs):
        for i in range(1, 4):
            (upload / f"chunk_{i}.csv").write_text(f"'{i}\n", encoding="utf-8")

    monkeypatch.setattr(q, "split_csv_file", split)
    monkeypatch.setattr(q, "start_driver", lambda **kw: SimpleNamespace(quit=lambda: None))
    monkeypatch.setattr(q, "login_to_apex", lambda *a, **kw: None)
    monkeypatch.setattr(q.time, "sleep", lambda _: None)

    in_flight = {"count": 0}
    uploads = []

    def send(driver, file, **kwargs):
        uploads.append(file.name)
        if in_flight["count"] >= 1:
            return (q.UPLOAD_QUOTA, "ORA-20900")
        in_flight["count"] += 1
        return (q.UPLOAD_OK, "")

    monkeypatch.setattr(q, "upload_with_quota_wait", send)

    def harvest(driver, host, file, tracker_path, download_dir, **kwargs):
        update_tracker(tracker_path, file.name, downloaded=True)
        in_flight["count"] = max(0, in_flight["count"] - 1)
        return True

    monkeypatch.setattr(q, "_harvest_report", harvest)
    monkeypatch.setattr(q, "merge_csv_files", lambda *a, **kw: "result.csv")

    assert q.upload_apex(
        source, upload_dir=upload, download_dir=downloads,
        tracker_dir=tracker, merged_dir=tmp_path / "merged",
    ) == "result.csv"
    assert uploads == ["chunk_1.csv", "chunk_2.csv", "chunk_2.csv", "chunk_3.csv", "chunk_3.csv"]


def test_quota_full_moves_to_next_healthy_host_before_harvest(monkeypatch, tmp_path):
    import apex_query as q
    from types import SimpleNamespace

    source = tmp_path / "source.csv"
    source.write_text("AWB\n1\n2\n3\n", encoding="utf-8")
    upload = tmp_path / "upload"
    downloads = tmp_path / "downloads"
    tracker = tmp_path / "tracker"
    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(
        apex_hosts=["ccc02", "ccc04"], apex_username="test", apex_password="test"))
    monkeypatch.setattr(q, "extract_awb_from_csv", lambda _: {"1", "2", "3"})

    def split(*args, **kwargs):
        for i in range(1, 4):
            (upload / f"chunk_{i}.csv").write_text(f"'{i}\n", encoding="utf-8")

    monkeypatch.setattr(q, "split_csv_file", split)
    monkeypatch.setattr(q, "start_driver", lambda **kw: SimpleNamespace(quit=lambda: None))
    monkeypatch.setattr(q.time, "sleep", lambda _: None)

    current = {"host": None}
    events, ccc02_slots = [], {"n": 0}

    def login(driver, url, **kw):
        current["host"] = "ccc02" if "ccc02" in url else "ccc04"

    monkeypatch.setattr(q, "login_to_apex", login)

    def send(driver, file, **kwargs):
        host = current["host"]
        if host == "ccc02" and ccc02_slots["n"] >= 1:
            events.append(("quota", host, file.name))
            return (q.UPLOAD_QUOTA, "ORA-20900")
        if host == "ccc02":
            ccc02_slots["n"] += 1
        events.append(("upload", host, file.name))
        return (q.UPLOAD_OK, "")

    monkeypatch.setattr(q, "upload_with_quota_wait", send)

    def harvest(driver, host, file, tracker_path, download_dir, **kwargs):
        events.append(("harvest", host, file.name))
        update_tracker(tracker_path, file.name, downloaded=True)
        if host == "ccc02":
            ccc02_slots["n"] = max(0, ccc02_slots["n"] - 1)
        return True

    monkeypatch.setattr(q, "_harvest_report", harvest)
    monkeypatch.setattr(q, "merge_csv_files", lambda *a, **kw: "result.csv")

    assert q.upload_apex(
        source, upload_dir=upload, download_dir=downloads,
        tracker_dir=tracker, merged_dir=tmp_path / "merged",
    ) == "result.csv"

    first_harvest = next(i for i, ev in enumerate(events) if ev[0] == "harvest")
    before = events[:first_harvest]
    assert ("upload", "ccc02", "chunk_1.csv") in before
    assert ("quota", "ccc02", "chunk_2.csv") in before
    assert ("upload", "ccc04", "chunk_2.csv") in before
    assert ("upload", "ccc04", "chunk_3.csv") in before
    assert all(ev[0] != "harvest" for ev in before)


def test_on_process_host_does_not_block_500_failover(monkeypatch, tmp_path):
    import apex_query as q
    from types import SimpleNamespace

    source = tmp_path / "source.csv"
    source.write_text("AWB\n1\n2\n3\n4\n5\n6\n", encoding="utf-8")
    upload = tmp_path / "upload"
    downloads = tmp_path / "downloads"
    tracker = tmp_path / "tracker"
    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(
        apex_hosts=["ccc02", "ccc03", "ccc04"], apex_username="test", apex_password="test"))
    monkeypatch.setattr(q, "extract_awb_from_csv", lambda _: {str(i) for i in range(1, 7)})

    def split(*args, **kwargs):
        for i in range(1, 7):
            (upload / f"chunk_{i}.csv").write_text(f"'{i}\n", encoding="utf-8")

    monkeypatch.setattr(q, "split_csv_file", split)
    monkeypatch.setattr(q, "start_driver", lambda **kw: SimpleNamespace(quit=lambda: None))
    monkeypatch.setattr(q.time, "sleep", lambda _: None)

    current = {"host": None}
    uploads, harvests = [], []
    ccc02_slots = {"n": 0}

    def login(driver, url, **kw):
        current["host"] = "ccc02" if "ccc02" in url else "ccc03" if "ccc03" in url else "ccc04"

    monkeypatch.setattr(q, "login_to_apex", login)

    def send(driver, file, **kwargs):
        host = current["host"]
        uploads.append((host, file.name))
        if host == "ccc02" and ccc02_slots["n"] >= 1:
            return (q.UPLOAD_QUOTA, "ORA-20900")
        if host == "ccc02":
            ccc02_slots["n"] += 1
        return (q.UPLOAD_OK, "")

    monkeypatch.setattr(q, "upload_with_quota_wait", send)

    def harvest(driver, host, file, tracker_path, download_dir, **kwargs):
        harvests.append((host, file.name))
        if host == "ccc02":
            if any(h == "ccc04" for h, _ in harvests):
                update_tracker(tracker_path, file.name, downloaded=True)
                ccc02_slots["n"] = max(0, ccc02_slots["n"] - 1)
                return True
            raise PendingReportError("On Process")
        if host == "ccc03":
            raise q.HostApiError("Error API 500")
        update_tracker(tracker_path, file.name, downloaded=True)
        return True

    monkeypatch.setattr(q, "_harvest_report", harvest)
    monkeypatch.setattr(q, "merge_csv_files", lambda *a, **kw: "result.csv")

    assert q.upload_apex(
        source, upload_dir=upload, download_dir=downloads,
        tracker_dir=tracker, merged_dir=tmp_path / "merged",
    ) == "result.csv"

    assert harvests[0][0] == "ccc02"
    assert any(host == "ccc03" for host, _ in harvests)
    assert any(host == "ccc04" for host, _ in harvests)
    assert any(host == "ccc04" for host, _ in uploads)
    first_ccc04 = next(i for i, (host, _) in enumerate(harvests) if host == "ccc04")
    ccc02_after_failover = next(
        i for i, (host, _) in enumerate(harvests)
        if host == "ccc02" and i > first_ccc04
    )
    assert first_ccc04 < ccc02_after_failover
