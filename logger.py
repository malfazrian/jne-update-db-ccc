import os
import re
import sys
import threading
from pathlib import Path
from datetime import datetime, timedelta

DEFAULT_LOG_RETENTION_DAYS = 7
LOG_STARTED_RE = re.compile(
    r"^=== Log started at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ===\s*$"
)


def prune_old_log_entries(filepath, retention_days=DEFAULT_LOG_RETENTION_DAYS, now=None):
    """Keep log runs started within retention_days; drop older runs.

    Runs are split on DualLogger headers (`=== Log started at ... ===`).
    Lines without a header belong to the preceding run. Returns the number
    of lines removed. If no headers are found, the file is left unchanged.
    """
    if retention_days is None or retention_days < 0:
        return 0

    path = Path(filepath)
    if not path.exists() or not path.is_file():
        return 0

    text = path.read_text(encoding="utf-8", errors="replace")
    if not text:
        return 0

    lines = text.splitlines(keepends=True)
    cutoff = (now or datetime.now()) - timedelta(days=retention_days)
    keep_from = None
    saw_header = False

    for index, line in enumerate(lines):
        match = LOG_STARTED_RE.match(line.rstrip("\r\n"))
        if not match:
            continue
        saw_header = True
        started_at = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
        if started_at >= cutoff:
            keep_from = index
            break

    if not saw_header:
        return 0

    kept = [] if keep_from is None else lines[keep_from:]
    removed = len(lines) - len(kept)
    if removed == 0:
        return 0

    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text("".join(kept), encoding="utf-8")
    try:
        os.replace(tmp_path, path)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise
    return removed


class DualLogger:
    def __init__(self, filepath, retention_days=DEFAULT_LOG_RETENTION_DAYS, now=None):
        self.terminal = sys.__stdout__
        self._lock = threading.Lock()
        self._closed = False

        # Buat folder log jika belum ada
        log_path = Path(filepath)
        log_path.parent.mkdir(parents=True, exist_ok=True)

        removed = 0
        try:
            removed = prune_old_log_entries(
                log_path, retention_days=retention_days, now=now
            )
        except OSError:
            removed = 0

        self.log = open(filepath, "a", encoding="utf-8")
        self.write(f"\n\n=== Log started at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        if removed:
            self.write(
                f"Log cleanup: removed {removed} line(s) older than "
                f"{retention_days} day(s)\n"
            )

    def write(self, message):
        with self._lock:
            if self._closed:
                raise ValueError("I/O operation on closed logger")
            self.terminal.write(message)
            self.log.write(message)
            self.log.flush()

    def flush(self):
        with self._lock:
            if self._closed:
                return
            self.terminal.flush()
            self.log.flush()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self.log.flush()
            self.log.close()
            self._closed = True


if __name__ == "__main__":
    default_log = Path(__file__).resolve().parent / "temp" / "tracker" / "log.txt"
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else default_log
    days = int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_LOG_RETENTION_DAYS
    try:
        dropped = prune_old_log_entries(target, retention_days=days)
    except OSError as exc:
        print(f"Could not prune {target}: {exc}")
        print("The file is in use. It will be cleaned when the next pipeline run starts.")
        sys.exit(1)
    print(f"Removed {dropped} line(s) older than {days} day(s) from {target}")
