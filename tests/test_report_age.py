import json
from datetime import datetime, timedelta

import pytest

from apex_ops import (
    HostApiError, PendingReportError, StaleReportError, click_download_link,
    is_hard_api_error, parse_apex_created_date, row_matches_chunk, chunk_search_key,
)


def test_parse_created_date_apex_format():
    assert parse_apex_created_date("22-AUG-2026 10:40") == datetime(2026, 8, 22, 10, 40)


def test_parse_created_date_locale_id_dan_tanpa_jam():
    assert parse_apex_created_date("05-AGU-2026") == datetime(2026, 8, 5)


def test_parse_created_date_tidak_dikenal():
    assert parse_apex_created_date("-") is None
    assert parse_apex_created_date("") is None


class FakeLink:
    def __init__(self, href="https://example/p_fn=report_ok.csv"):
        self.href = href
        self.clicked = False

    def get_attribute(self, name):
        return self.href

    def click(self):
        self.clicked = True


class FakeCell:
    def __init__(self, text, links=()):
        self.text = text
        self._links = list(links)

    def find_elements(self, by, value):
        return self._links


class FakeRow:
    def __init__(self, filename, created_text, error="-", links=()):
        self.cells = {
            "FILENAME": FakeCell(filename),
            "CREATED_DATE": FakeCell(created_text),
            "ERROR": FakeCell(error),
            "DOWNLOAD": FakeCell("-", links),
        }

    def find_elements(self, by, value):
        return list(self.cells.values())

    def find_element(self, by, xpath):
        for key, cell in self.cells.items():
            if key in xpath:
                return cell
        raise AssertionError(xpath)


class FakeField:
    def clear(self):
        pass

    def send_keys(self, value):
        pass

    def click(self):
        pass


class FakeDriver:
    page_source = ""

    def __init__(self, rows):
        self.rows = rows
        self.refreshed = 0

    def find_element(self, by, value):
        return FakeField()

    def find_elements(self, by, value):
        if "noDataMsg" in value:
            return []
        if "tbody tr td" in value:
            return [object()]
        return self.rows

    def refresh(self):
        self.refreshed += 1


def _run(driver, **kwargs):
    return click_download_link(driver, file_prefix="report", max_no_data_rounds=0, **kwargs)


def test_chunk_search_key_strips_retry_letters():
    assert chunk_search_key("update awb OPEN NOV 131126 23_51644abcabc") == (
        "update awb OPEN NOV 131126 23_51644"
    )
    assert row_matches_chunk(
        "update awb OPEN NOV 131126 23_51644_10301625.csv",
        "update awb OPEN NOV 131126 23_51644abcabc",
    )
    assert row_matches_chunk(
        "update awb OPEN NOV 131126 23_51644abc.csv",
        "update awb OPEN NOV 131126 23_51644abcabc",
    )
    assert not row_matches_chunk(
        "update awb OPEN NOV 131126 23_516445.csv",
        "update awb OPEN NOV 131126 23_51644abc",
    )


def test_api_500_without_link_uses_older_row_with_link(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    baru = (datetime.now() - timedelta(minutes=10)).strftime("%d-%b-%Y %H:%M").upper()
    link = FakeLink()
    driver = FakeDriver([
        FakeRow("report_1a.csv", baru, error="Error API 500."),
        FakeRow("report_1.csv", baru, links=[link]),
    ])

    assert click_download_link(
        driver, file_prefix="report_1a", max_no_data_rounds=0
    ) == "report_ok.csv"
    assert link.clicked


def test_hard_api_error_only_500_and_502():
    assert is_hard_api_error("Error API 500.")
    assert is_hard_api_error("Error API 502")
    assert not is_hard_api_error("Error On Push")
    assert not is_hard_api_error("-")
    assert not is_hard_api_error("")


def test_api_500_raises_host_api_error_immediately(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    baru = (datetime.now() - timedelta(minutes=10)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([FakeRow("report_1.csv", baru, error="Error API 500.")])

    with pytest.raises(HostApiError, match="500"):
        _run(driver, max_report_age=75 * 60, max_api_error_rounds=1)
    assert driver.refreshed == 0


def test_old_retry_500s_are_ignored_while_current_is_waited(monkeypatch, capsys):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    baru = (datetime.now() - timedelta(minutes=10)).strftime("%d-%b-%Y %H:%M").upper()
    lama = (datetime.now() - timedelta(hours=3)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([
        FakeRow("report_1abcabc.csv", baru, error="Error API 500."),
        FakeRow("report_1abcab.csv", lama, error="Error API 500."),
        FakeRow("report_1a.csv", lama, error="No Data Found, Please Try Again...."),
        FakeRow("report_1.csv", lama, error="No Data Found, Please Try Again...."),
    ])

    import time as _t
    with pytest.raises(TimeoutError):
        click_download_link(
            driver, file_prefix="report_1abcabc",
            max_no_data_rounds=0, max_report_age=75 * 60,
            deadline_ts=_t.time() + 0.001,
            max_api_error_rounds=0,
        )
    log = capsys.readouterr().out
    assert "report_1abcab.csv" not in log
    assert "Please Try Again" not in log
    assert "upload ulang" in log


def test_api_500_after_rounds_raises_host_api_error(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    baru = (datetime.now() - timedelta(minutes=10)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([FakeRow("report_1.csv", baru, error="Error API 500.")])

    with pytest.raises(HostApiError, match="setelah 1 kali cek"):
        _run(driver, max_api_error_rounds=1, max_report_age=75 * 60)
    assert driver.refreshed == 0


def test_on_push_is_waited_like_on_process(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    baru = (datetime.now() - timedelta(minutes=10)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([FakeRow("report_1.csv", baru, error="Error On Push")])

    import time as _t
    with pytest.raises(TimeoutError):
        _run(
            driver, max_api_error_rounds=1, max_report_age=75 * 60,
            deadline_ts=_t.time() + 0.001,
        )
    assert driver.refreshed >= 1


def test_on_push_raises_pending_when_not_waiting(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    baru = (datetime.now() - timedelta(minutes=10)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([FakeRow("report_1.csv", baru, error="Error On Push")])

    with pytest.raises(PendingReportError, match="masih diproses"):
        _run(
            driver, max_api_error_rounds=1, max_report_age=75 * 60,
            wait_while_processing=False,
        )
    assert driver.refreshed == 0


def test_on_process_does_not_raise_host_api_error(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    baru = (datetime.now() - timedelta(minutes=10)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([FakeRow("report_1.csv", baru)])

    import time as _t
    with pytest.raises(TimeoutError):
        _run(
            driver, max_api_error_rounds=3, max_report_age=75 * 60,
            deadline_ts=_t.time() + 0.001,
        )
    assert driver.refreshed >= 1


def test_api_500_stale_masih_reupload(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    lama = (datetime.now() - timedelta(hours=2)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([FakeRow("report_1.csv", lama, error="Error API 500.")])

    with pytest.raises(StaleReportError):
        _run(driver, max_report_age=75 * 60, max_api_error_rounds=3)


def test_report_basi_langsung_dilaporkan(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    lama = (datetime.now() - timedelta(hours=2)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([FakeRow("report_1.csv", lama)])

    with pytest.raises(StaleReportError):
        _run(driver, max_report_age=75 * 60)


def test_report_masih_muda_tetap_ditunggu(monkeypatch):
    monkeypatch.setattr("apex_ops.time.sleep", lambda *_: None)
    monkeypatch.setattr("apex_ops.WebDriverWait", lambda *_a, **_k: type("W", (), {"until": lambda self, c: True})())

    baru = (datetime.now() - timedelta(minutes=10)).strftime("%d-%b-%Y %H:%M").upper()
    driver = FakeDriver([FakeRow("report_1.csv", baru)])

    import time as _t
    with pytest.raises(TimeoutError):
        _run(driver, max_report_age=75 * 60, deadline_ts=_t.time() + 0.001)


def test_harvest_timeouts_dari_config(monkeypatch):
    from types import SimpleNamespace
    import apex_query as q

    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(
        apex_max_report_age_minutes=120,
        apex_per_file_download_timeout_minutes=90,
    ))
    per_file, max_age = q._harvest_timeouts()
    assert per_file == 90 * 60
    assert max_age == 120 * 60


def test_harvest_timeouts_fallback_bila_config_kosong(monkeypatch):
    from types import SimpleNamespace
    import apex_query as q

    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace())
    per_file, max_age = q._harvest_timeouts()
    assert per_file == q.PER_FILE_DOWNLOAD_TIMEOUT_MINUTES * 60
    assert max_age == q.MAX_REPORT_AGE_MINUTES * 60


def test_load_app_config_membaca_batas_tunggu_apex(monkeypatch, tmp_path):
    from config import load_app_config

    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({
        "table_reference": "t",
        "status_pod_excel_path": "s",
        "posisi_file": "p",
        "hub_file": "h",
        "input_base_path": "i",
        "apex_hosts": ["ccc01"],
        "apex_username": "u",
        "apex_password": "p",
        "apex_max_report_age_minutes": 150,
        "apex_per_file_download_timeout_minutes": 110,
    }), encoding="utf-8")
    monkeypatch.setenv("BOT_CONFIG_FILE", str(cfg_file))

    cfg = load_app_config()
    assert cfg.apex_max_report_age_minutes == 150
    assert cfg.apex_per_file_download_timeout_minutes == 110
