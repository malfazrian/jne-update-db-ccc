import pandas as pd
from openpyxl import load_workbook

from template_saver import TemplateSaver


def values(path):
    book = load_workbook(path, read_only=True)
    try:
        return list(book.active.values)
    finally:
        book.close()


def test_invalid_rows_go_to_month_blank_before_deduplication(tmp_path):
    folder = tmp_path / "9. SEPTEMBER 2026"
    folder.mkdir()
    data = pd.DataFrame({
        "AWB": [None, "123", "123", "456"],
        "STATUS_POD_UPDATE": ["Invalid AWB", "Invalid AWB", "On Process", "Success"],
        "TGL_ENTRY": pd.to_datetime([None, None, "2026-09-14", "2026-09-14"]),
    })
    original = data.copy(deep=True)
    TemplateSaver().save(data, str(folder))
    blank = values(folder / "BLANK" / "BLANK.xlsx")
    assert len(blank) == 3
    assert [row[1] for row in blank[1:]] == ["Invalid AWB", "Invalid AWB"]
    assert [row[1] for row in values(folder / "OPEN SEP.xlsx")[1:]] == ["On Process"]
    assert [row[1] for row in values(folder / "CLOSE 1.xlsx")[1:]] == ["Success"]
    pd.testing.assert_frame_equal(data, original)


def test_all_invalid_and_existing_blank_file_are_preserved(tmp_path):
    data = pd.DataFrame({"AWB": [None], "STATUS_POD_UPDATE": ["Invalid AWB"]})
    saver = TemplateSaver()
    saver.save(data, str(tmp_path))
    saved = (tmp_path / "BLANK" / "BLANK.xlsx").read_bytes()
    saver.save(data, str(tmp_path))
    assert (tmp_path / "BLANK" / "BLANK.xlsx").read_bytes() == saved
    assert (tmp_path / "BLANK" / "BLANK 1.xlsx").exists()
    assert not list(tmp_path.glob("OPEN*.xlsx"))
    assert not list(tmp_path.glob("CLOSE*.xlsx"))
