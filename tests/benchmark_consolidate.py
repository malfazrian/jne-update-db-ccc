"""Manual synthetic memory check: python tests/benchmark_consolidate.py [rows]."""
import sys
from pathlib import Path
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from openpyxl import Workbook
from consolidate_open import stream_merge


if __name__ == "__main__":
    import argparse
    import psutil
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=int, nargs="?", default=100_000)
    parser.add_argument("--source", type=Path, nargs="+", help="Read-only benchmark of existing XLSX files")
    parser.add_argument("--scratch-dir", type=Path)
    args = parser.parse_args()
    count = args.rows
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="open-benchmark-", dir=args.scratch_dir) as scratch:
        root = Path(scratch)
        if args.source:
            sources = args.source
        else:
            wb = Workbook(write_only=True)
            ws = wb.create_sheet()
            ws.append([f"COLUMN_{i}" for i in range(10)])
            for row in range(count):
                ws.append([f"value_{row}_{col}" for col in range(10)])
            source = root / "source.xlsx"
            wb.save(source)
            sources = [source]
        outputs, rows = stream_merge(sources, root / "out", "OPEN SEP", limit=1_000_000 if args.source else 25_000)
        memory = psutil.Process().memory_info()
        print(f"rows={rows} parts={len(outputs)} "
              f"peak_memory_mb={getattr(memory, 'peak_wset', memory.rss) / 1024**2:.1f} "
              f"seconds={time.monotonic() - start:.1f}")
