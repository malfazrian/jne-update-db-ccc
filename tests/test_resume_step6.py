from resume_step6 import load_processed_rt


def test_load_processed_rt_returns_fresh_empty_fallback_when_file_missing(
    tmp_path, capsys
):
    missing = tmp_path / "processed_status_rt_data.csv"

    first = load_processed_rt(missing)
    second = load_processed_rt(missing)
    first["mutated"] = [1]

    assert second.empty
    assert "Processed RT file not found" in capsys.readouterr().out


def test_load_processed_rt_reads_existing_csv_as_strings(tmp_path):
    path = tmp_path / "processed_status_rt_data.csv"
    path.write_text("AWB - Copy,QTY\nRT1,001\n", encoding="utf-8")

    result = load_processed_rt(path)

    assert result.loc[0, "AWB - Copy"] == "RT1"
    assert result.loc[0, "QTY"] == "001"
