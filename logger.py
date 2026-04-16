import sys
import threading
from pathlib import Path
from datetime import datetime

class DualLogger:
    def __init__(self, filepath):
        self.terminal = sys.__stdout__
        self._lock = threading.Lock()

        # Buat folder log jika belum ada
        log_path = Path(filepath)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        
        self.log = open(filepath, "a", encoding="utf-8")
        self.write(f"\n\n=== Log started at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ===\n")

    def write(self, message):
        with self._lock:
            self.terminal.write(message)
            self.log.write(message)

    def flush(self):
        with self._lock:
            self.terminal.flush()
            self.log.flush()