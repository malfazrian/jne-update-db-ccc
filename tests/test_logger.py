import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from logger import DualLogger, prune_old_log_entries
from update_db import run_with_logging


def test_write_is_durable_when_process_is_forcefully_terminated(tmp_path):
    log_path = tmp_path / "log.txt"
    script = """
import sys
import time
from logger import DualLogger

logger = DualLogger(sys.argv[1])
logger.write("message before forced termination\\n")
print("READY", flush=True)
time.sleep(60)
"""

    process = subprocess.Popen(
        [sys.executable, "-c", script, str(log_path)],
        cwd=Path(__file__).resolve().parents[1],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:
        for line in process.stdout:
            if line.strip() == "READY":
                break
        else:
            pytest.fail(process.stderr.read())
        process.kill()
        process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    assert "message before forced termination" in log_path.read_text(
        encoding="utf-8"
    )


def test_close_is_idempotent(tmp_path):
    logger = DualLogger(tmp_path / "log.txt")

    logger.close()
    logger.close()

    with pytest.raises(ValueError):
        logger.log.write("closed")


def test_run_with_logging_records_completed_status(tmp_path):
    log_path = tmp_path / "log.txt"

    run_with_logging(lambda: print("pipeline output"), log_path)

    content = log_path.read_text(encoding="utf-8")
    assert "pipeline output" in content
    assert "Run status: COMPLETED" in content


def test_run_with_logging_records_interrupted_status_and_reraises(tmp_path):
    log_path = tmp_path / "log.txt"

    def interrupt():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_with_logging(interrupt, log_path)

    assert "Run status: INTERRUPTED" in log_path.read_text(encoding="utf-8")


def test_run_with_logging_records_failed_status_and_reraises(tmp_path):
    log_path = tmp_path / "log.txt"

    def fail():
        raise RuntimeError("pipeline broke")

    with pytest.raises(RuntimeError, match="pipeline broke"):
        run_with_logging(fail, log_path)

    content = log_path.read_text(encoding="utf-8")
    assert "Run status: FAILED" in content
    assert "RuntimeError: pipeline broke" in content


def _log_run(started_at, body):
    return f"=== Log started at {started_at} ===\n{body}\n"


def test_prune_old_log_entries_keeps_last_seven_days(tmp_path):
    log_path = tmp_path / "log.txt"
    log_path.write_text(
        _log_run("2026-10-01 21:00:00", "old july leftover")
        + _log_run("2026-10-14 21:00:00", "just outside window")
        + _log_run("2026-10-15 21:00:00", "keep this run")
        + "continuation line without timestamp\n"
        + _log_run("2026-10-22 07:53:33", "latest run"),
        encoding="utf-8",
    )

    removed = prune_old_log_entries(
        log_path, retention_days=7, now=datetime(2026, 10, 22, 12, 0, 0)
    )

    content = log_path.read_text(encoding="utf-8")
    assert removed > 0
    assert "old july leftover" not in content
    assert "just outside window" not in content
    assert "keep this run" in content
    assert "continuation line without timestamp" in content
    assert "latest run" in content
    assert content.startswith("=== Log started at 2026-10-15 21:00:00 ===")


def test_prune_old_log_entries_clears_file_when_all_runs_are_old(tmp_path):
    log_path = tmp_path / "log.txt"
    log_path.write_text(
        _log_run("2026-07-25 09:02:46", "ancient"),
        encoding="utf-8",
    )

    removed = prune_old_log_entries(
        log_path, retention_days=7, now=datetime(2026, 10, 22, 12, 0, 0)
    )

    assert removed == 2
    assert log_path.read_text(encoding="utf-8") == ""


def test_prune_old_log_entries_leaves_unmarked_log_unchanged(tmp_path):
    log_path = tmp_path / "log.txt"
    original = "Found 3 matching Excel files:\nfile-a.xlsx\n"
    log_path.write_text(original, encoding="utf-8")

    removed = prune_old_log_entries(
        log_path, retention_days=7, now=datetime(2026, 10, 22, 12, 0, 0)
    )

    assert removed == 0
    assert log_path.read_text(encoding="utf-8") == original


def test_dual_logger_prunes_on_open(tmp_path):
    log_path = tmp_path / "log.txt"
    log_path.write_text(
        _log_run("2026-07-25 09:02:46", "drop me")
        + _log_run("2026-10-20 21:00:00", "keep me"),
        encoding="utf-8",
    )

    logger = DualLogger(
        log_path, retention_days=7, now=datetime(2026, 10, 22, 12, 0, 0)
    )
    logger.close()

    content = log_path.read_text(encoding="utf-8")
    assert "drop me" not in content
    assert "keep me" in content
    assert "Log cleanup: removed" in content
