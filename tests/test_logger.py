import subprocess
import sys
from pathlib import Path

import pytest

from logger import DualLogger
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
