from pathlib import Path
from types import SimpleNamespace

import apex_query as q
from file_ops import update_tracker
from resume_update_db import discover_sources
from update_db import make_step_dirs, build_step1_worker_dir


def test_resume_directory_setup_preserves_artifacts(tmp_path):
    upload, download = make_step_dirs(tmp_path, "awb")
    for folder in (upload, download):
        (folder / "saved.csv").write_text("saved", encoding="utf-8")
    make_step_dirs(tmp_path, "awb", resume=True)
    assert all((folder / "saved.csv").read_text() == "saved" for folder in (upload, download))


def test_completed_resume_never_starts_browser_or_reads_original(monkeypatch, tmp_path):
    upload, download = make_step_dirs(tmp_path, "awb")
    tracker = tmp_path / "tracker"
    tracker.mkdir()
    chunk = upload / "chunk_123.csv"
    chunk.write_text("'123\n", encoding="utf-8")
    result = download / "chunk_123_999.csv"
    result.write_text("AWB\n123\n", encoding="utf-8")
    update_tracker(tracker / "status_tracker.csv", chunk.name,
                   uploaded=True, downloaded=True, uploaded_host="ccc02")
    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(apex_hosts=["ccc02"]))
    monkeypatch.setattr(q, "start_driver", lambda **kw: (_ for _ in ()).throw(AssertionError("browser started")))
    output = q.upload_apex(tmp_path / "missing.xlsx", upload_dir=upload,
                           download_dir=download, merged_dir=tmp_path / "merged",
                           tracker_dir=tracker, resume=True)
    assert output
    assert chunk.exists() and result.exists()


def test_legacy_sources_match_worker_names_not_discovery_positions(tmp_path):
    sources = [str(tmp_path / f"{name}.xlsx") for name in ("OPEN A", "OPEN SKIP", "OPEN B")]
    log_dir = tmp_path / "temp" / "tracker"
    log_dir.mkdir(parents=True)
    (log_dir / "log.txt").write_text("Found 3 matching Excel files:\n" + "\n".join(sources), encoding="utf-8")
    for index, source in enumerate((sources[0], sources[2]), 1):
        build_step1_worker_dir(tmp_path / "temp", index, Path(source)).mkdir(parents=True)
    assert discover_sources(tmp_path) == [sources[0], sources[2]]


def test_resume_harvests_known_host_and_renames_only_unowned(monkeypatch, tmp_path):
    upload, download = make_step_dirs(tmp_path, "awb")
    tracker = tmp_path / "tracker"
    tracker.mkdir()
    for name in ("done_111.csv", "waiting_222.csv", "retry_333.csv"):
        (upload / name).write_text("'123\n", encoding="utf-8")
    state = tracker / "status_tracker.csv"
    update_tracker(state, "done_111.csv", uploaded=True, uploaded_host="ccc02", downloaded=True)
    update_tracker(state, "waiting_222.csv", uploaded=True, uploaded_host="ccc02")
    monkeypatch.setattr(q, "load_app_config", lambda: SimpleNamespace(
        apex_hosts=["ccc02"], apex_username="test", apex_password="test"))
    monkeypatch.setattr(q, "start_driver", lambda **kw: SimpleNamespace(quit=lambda: None))
    monkeypatch.setattr(q, "login_to_apex", lambda *a, **kw: None)
    uploads, harvests = [], []
    monkeypatch.setattr(q, "upload_with_quota_wait", lambda driver, file:
                        (uploads.append(file.name) or q.UPLOAD_OK, ""))
    def harvest(driver, host, file, tracker_path, folder):
        harvests.append(file.name)
        update_tracker(tracker_path, file.name, downloaded=True)
        return True
    monkeypatch.setattr(q, "_harvest_report", harvest)
    monkeypatch.setattr(q, "merge_csv_files", lambda *a, **kw: "merged.csv")
    q.upload_apex(tmp_path / "missing.xlsx", upload_dir=upload, download_dir=download,
                  tracker_dir=tracker, merged_dir=tmp_path / "merged", resume=True)
    assert uploads == ["retry_333a.csv"]
    assert set(harvests) == {"waiting_222.csv", "retry_333a.csv"}
