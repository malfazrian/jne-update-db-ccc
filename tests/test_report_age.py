from datetime import datetime, timedelta

import pytest

from apex_ops import (
    StaleReportError, click_download_link, parse_apex_created_date,
)


def test_parse_created_date_apex_format():
    assert parse_apex_created_date("22-AUG-2026 10:40") == datetime(2026, 8, 22, 10, 40)


def test_parse_created_date_locale_id_dan_tanpa_jam():
    assert parse_apex_created_date("05-AGU-2026") == datetime(2026, 8, 5)


def test_parse_created_date_tidak_dikenal():
    assert parse_apex_created_date("-") is None
    assert parse_apex_created_date("") is None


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
