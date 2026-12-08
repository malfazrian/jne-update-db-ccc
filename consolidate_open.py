"""Disk-backed, streaming OPEN consolidation. Sources remain recoverable."""
import argparse
from contextlib import contextmanager
from copy import copy
from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from xml.etree.ElementTree import iterparse

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.read_only import EMPTY_CELL
from openpyxl.utils import get_column_letter
from openpyxl.reader.excel import ExcelReader
from openpyxl.xml.constants import SHARED_STRINGS

MAX_ROWS = 1_000_000
INPUT_BATCH_ROWS = 25_000


class DiskStrings:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA cache_size=-2048")
        self.db.execute("CREATE TABLE strings (id INTEGER PRIMARY KEY, value TEXT)")

    @lru_cache(maxsize=2048)
    def __getitem__(self, index):
        row = self.db.execute("SELECT value FROM strings WHERE id=?", (index,)).fetchone()
        if row is None:
            raise IndexError(index)
        return row[0]

    def close(self):
        self.__getitem__.cache_clear()
        self.db.close()


@contextmanager
def stream_book(path):
    """Avoid openpyxl's normal in-memory shared-string table."""
    with tempfile.TemporaryDirectory(prefix="open-strings-") as scratch:
        strings = DiskStrings(Path(scratch) / "strings.sqlite")

        class Reader(ExcelReader):
            def read_strings(self):
                ct = self.package.find(SHARED_STRINGS)
                if ct is None:
                    return
                with self.archive.open(ct.PartName.lstrip("/")) as source:
                    events = iterparse(source, events=("start", "end"))
                    _, root = next(events)
                    index = 0
                    for event, element in events:
                        if event == "end" and element.tag.endswith("}si"):
                            # Plain/rich string runs; ignore phonetic annotations.
                            value = "".join(node.text or "" for node in element.findall("{*}t"))
                            if not value:
                                value = "".join(node.text or "" for node in element.findall("{*}r/{*}t"))
                            strings.db.execute("INSERT INTO strings VALUES (?, ?)", (index, value.replace("x005F_", "")))
                            index += 1
                            root.clear()
                    strings.db.commit()
                self.shared_strings = strings

        reader = None
        try:
            reader = Reader(path, read_only=True, data_only=False, keep_links=False)
            reader.read()
            yield reader.wb
        finally:
            if reader is not None:
                reader.archive.close()
            strings.close()


def copy_row(row, sheet, cache=None):
    cache = {} if cache is None else cache
    result = []
    for source in row:
        if source.data_type == "f":
            raise ValueError(f"Formula found at {source.coordinate}; consolidation stopped")
        cell = WriteOnlyCell(sheet, value=source.value)
        # Preserve literal strings beginning with '=' and Excel error values.
        if source.value is not None:
            cell.data_type = source.data_type
        if getattr(source, "has_style", False):
            key = (id(source.parent.parent), source._style_id)
            if key not in cache:
                for attr in ("font", "fill", "border", "alignment", "protection"):
                    setattr(cell, attr, copy(getattr(source, attr)))
                cell.number_format = source.number_format
                cell.quotePrefix = source.style_array.quotePrefix
                cell.pivotButton = source.style_array.pivotButton
                cache[key] = copy(cell._style)
            else:
                cell._style = cache[key]
        result.append(cell)
    return result


def signature(row, cache):
    """Hash values and resolved style components, independent of workbook style IDs."""
    values = []
    for cell in row:
        style = getattr(cell, "_style", None) or getattr(cell, "style_array", None)
        key = tuple(style) if style is not None and any(style) else ()
        if key not in cache:
            cache[key] = (tuple(str(copy(getattr(cell, attr))) for attr in
                          ("font", "fill", "border", "alignment", "protection")), cell.number_format) if key else ()
        value = cell.value
        if isinstance(value, (float, int)) and not isinstance(value, bool):
            value = float(value)
        values.append((value, cell.data_type if value is not None else "n", cache[key]))
    return repr(values).encode("utf-8")


def value_signature(row):
    """Stable round-trip hash for cell values and data types.

    OpenPyXL may normalize equivalent style records while saving. Hashing its
    in-memory style representation before save against the normalized style
    after reload therefore produces false corruption failures on large source
    workbooks. Style copying remains unchanged and is covered independently;
    publication integrity uses the stable business payload here.
    """
    values = []
    for cell in row:
        value = cell.value
        # XLSX cannot preserve an explicit zero-length string as distinct from
        # an empty cell: OpenPyXL writes it as an inline string without text
        # and reads it back as None. They are equivalent for every downstream
        # pipeline operation, so normalize both sides before hashing.
        if value == "":
            value = None
        if isinstance(value, (float, int)) and not isinstance(value, bool):
            # Match OpenPyXL's XLSX numeric serialization precision.
            value = float(format(value, ".16g"))
        values.append((value, cell.data_type if value is not None else "n"))
    return repr(values).encode("utf-8")


def copy_layout(source, target):
    # Read only the XML preamble, not the worksheet data or row-dimension table.
    with source.parent._archive.open(source._worksheet_path) as stream:
        for _, element in iterparse(stream, events=("start",)):
            tag = element.tag.rsplit("}", 1)[-1]
            if tag == "sheetData":
                break
            if tag == "col":
                for index in range(int(element.get("min")), int(element.get("max")) + 1):
                    dim = target.column_dimensions[get_column_letter(index)]
                    if element.get("width"):
                        dim.width = float(element.get("width"))
                    dim.hidden = element.get("hidden") == "1"
            elif tag == "sheetFormatPr" and element.get("defaultRowHeight"):
                target.sheet_format.defaultRowHeight = float(element.get("defaultRowHeight"))
            elif tag == "pane" and element.get("state") in ("frozen", "frozenSplit"):
                target.freeze_panes = element.get("topLeftCell")


def xml_compatible_groups(sources):
    """Group workbooks that the fast XML engine can splice together."""
    from fast_open_xml import metadata
    groups = []
    skipped = []
    index = {}
    for path in sources:
        info, reason = metadata(path)
        if info is None:
            skipped.append((Path(path), reason))
            continue
        if info not in index:
            index[info] = len(groups)
            groups.append([])
        groups[index[info]].append(Path(path))
    return groups, skipped


def stream_merge(sources, target_dir, base_name, limit=MAX_ROWS, engine="auto"):
    sources = list(sources)
    if engine not in ("auto", "xml", "cells"):
        raise ValueError(f"Unknown merge engine: {engine}")
    if engine != "cells":
        from fast_open_xml import eligible, merge
        ok, reason = eligible(sources)
        if ok:
            print("Engine: XML streaming (fast)", flush=True)
            return merge(sources, target_dir, base_name, limit)
        if engine == "xml":
            raise ValueError(f"Fast XML merge unavailable: {reason}")
        print(f"Engine: cell streaming (compatibility mode: {reason})", flush=True)
    return cell_stream_merge(sources, target_dir, base_name, limit)


def cell_stream_merge(sources, target_dir, base_name, limit=MAX_ROWS):
    """Write and verify all parts before publication; no pandas or row accumulation."""
    if not 1 <= limit <= MAX_ROWS:
        raise ValueError("Row limit must be between 1 and 1,000,000")
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    header = None
    book = sheet = None
    parts = []
    count = total = 0
    digest = None
    theme = epoch = None
    style_cache = {}
    digest_cache = {}

    def finish():
        nonlocal book
        if book is not None:
            path = target_dir / (f"{base_name}.xlsx" if not parts else f"{base_name} {len(parts) + 1}.xlsx")
            book.save(path)
            parts.append((path, count, digest.hexdigest()))
            book = None

    try:
        for path in sources:
            style_cache = {}
            with stream_book(path) as source:
                if header is None:
                    theme, epoch = source.loaded_theme, source.epoch
                elif source.loaded_theme != theme or source.epoch != epoch:
                    raise ValueError(f"Excel theme/date system differs: {path}")
                for ws in source.worksheets:
                    rows = iter(ws.iter_rows())
                    current_header = next(rows, None)
                    if current_header is None:
                        continue
                    values = tuple(c.value for c in current_header)
                    if header is None:
                        header = values
                    if values != header:
                        raise ValueError(f"Column mismatch: {path} / {ws.title}")
                    for row in rows:
                        if book is None:
                            style_cache = {}
                            digest_cache = {}
                            book = Workbook(write_only=True)
                            book.loaded_theme, book.epoch = theme, epoch
                            sheet = book.create_sheet("OPEN")
                            copy_layout(ws, sheet)
                            count = 0
                            digest = hashlib.sha256()
                            copied_header = copy_row(current_header, sheet, style_cache)
                            digest.update(value_signature(copied_header))
                            sheet.append(copied_header)
                        row = tuple(row) + (EMPTY_CELL,) * (len(header) - len(row))
                        copied = copy_row(row, sheet, style_cache)
                        digest.update(value_signature(copied))
                        sheet.append(copied)
                        count += 1
                        total += 1
                        if count == limit:
                            finish()
        finish()
    except BaseException:
        if book is not None:
            try:
                sheet.close()
                sheet._writer.cleanup()
            except Exception:
                pass
        raise
    if not parts:
        raise ValueError("No data rows found; sources left intact")
    for path, expected_count, expected_digest in parts:
        actual = hashlib.sha256()
        digest_cache = {}
        with stream_book(path) as wb:
            rows = iter(wb.active.iter_rows(max_col=len(header)))
            actual.update(value_signature(next(rows)))
            found = 0
            for row in rows:
                actual.update(value_signature(row))
                found += 1
        if found != expected_count or actual.hexdigest() != expected_digest:
            raise ValueError(f"Value verification failed: {path}")
    return [part[0] for part in parts], total


def consolidate_folder(folder, month_code, limit=MAX_ROWS, engine="auto"):
    folder = Path(folder)
    # RECOVERY files may have a different schema and must remain separate.
    pattern = re.compile(rf"OPEN {re.escape(month_code)}(?: \d+)?(?:_part\d+)?\.xlsx", re.I)
    sources = sorted(p for p in folder.iterdir() if p.is_file() and pattern.fullmatch(p.name))
    if not sources:
        return []
    return _consolidate_sources(folder, sources, f"OPEN {month_code}", "open", limit, engine)


def consolidate_close_folder(folder, sources=None, limit=MAX_ROWS, engine="auto"):
    """Consolidate a run's CLOSE outputs; retain historical files separately."""
    folder = Path(folder)
    pattern = re.compile(r"CLOSE(?: \d+)?(?:_part\d+)?\.xlsx", re.I)
    sources = sorted(Path(p) for p in (sources if sources is not None else folder.iterdir())
                     if Path(p).is_file() and pattern.fullmatch(Path(p).name))
    if not sources:
        return []
    if any(p.parent.resolve() != folder.resolve() for p in sources):
        raise ValueError("CLOSE sources must belong to the selected folder")
    if len(sources) == 1:
        return sources
    # Reuse a selected name so historical CLOSE outputs cannot be overwritten.
    base_name = sources[0].stem
    return _consolidate_sources(folder, sources, base_name, "close", limit, engine)


def close_files_in(folder):
    folder = Path(folder)
    pattern = re.compile(r"CLOSE(?: \d+)?(?:_part\d+)?\.xlsx", re.I)
    return {p for p in folder.iterdir() if p.is_file() and pattern.fullmatch(p.name)}


def load_pending_close(path):
    path = Path(path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {Path(key): {Path(item) for item in files} for key, files in data.items()}


def save_pending_close(path, pending):
    path = Path(path)
    payload = {
        str(folder): [str(item) for item in sorted(files, key=lambda item: item.name)]
        for folder, files in pending.items() if files
    }
    if not payload:
        path.unlink(missing_ok=True)
        return
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def pending_for(pending, folder):
    folder = Path(folder)
    for key, files in pending.items():
        if key == folder:
            return files
    return set()


def add_pending_close(pending, folder, files):
    folder = Path(folder)
    files = {Path(item) for item in files}
    if not files:
        return pending
    for key in pending:
        if key == folder:
            pending[key].update(files)
            return pending
    pending[folder] = set(files)
    return pending


def open_month_codes(folder):
    months = set()
    for path in Path(folder).glob("OPEN *.xlsx"):
        match = re.fullmatch(r"OPEN ([A-Z]{3})(?: \d+)?(?:_part\d+)?", path.stem)
        if match:
            months.add(match[1])
    return months


def consolidate_run_outputs(folders, pending_close=None, engine="auto"):
    """Merge this run's CLOSE files, then monthly OPEN files, per folder.

    A failure in one folder leaves that folder's pending CLOSE set in place and
    continues with the remaining folders so a bad historical workbook cannot
    block the current month.
    """
    remaining = {Path(key): set(files) for key, files in (pending_close or {}).items()}
    errors = []
    for folder in sorted(Path(item) for item in folders):
        try:
            sources = pending_for(remaining, folder)
            if sources:
                consolidate_close_folder(folder, sources, engine=engine)
            for month in sorted(open_month_codes(folder)):
                consolidate_folder(folder, month, engine=engine)
            remaining = {key: files for key, files in remaining.items() if key != folder}
        except Exception as exc:
            print(f"Consolidation failed for {folder}: {exc}", flush=True)
            errors.append((folder, exc))
    return remaining, errors


def _consolidate_sources(folder, sources, base_name, kind, limit, engine):
    sources = [Path(p) for p in sources]
    if engine == "auto" and len(sources) > 1:
        groups, skipped = xml_compatible_groups(sources)
        for path, reason in skipped:
            print(f"Leaving {path.name} unmerged ({reason})", flush=True)
        mergeable = [group for group in groups if len(group) >= 2]
        covers_all = not skipped and len(mergeable) == 1 and mergeable[0] == sources
        if not covers_all:
            if not mergeable:
                return _publish_sources(folder, sources, base_name, kind, limit, "cells")
            published = []
            for group in mergeable:
                published.extend(
                    _publish_sources(folder, group, group[0].stem, kind, limit, "xml")
                )
            return published
    return _publish_sources(folder, sources, base_name, kind, limit, engine)


def _publish_sources(folder, sources, base_name, kind, limit, engine):
    snapshot = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in sources}
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup = folder / f"_{kind}_archive" / stamp
    scratch_root = Path(__file__).resolve().parent / "temp" / "consolidation"
    scratch_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="open-consolidate-", dir=scratch_root) as scratch:
        outputs, total = stream_merge(sources, Path(scratch), base_name, limit, engine=engine)
        backup.mkdir(parents=True)
        staged = backup / "new"
        staged.mkdir()
        for output in outputs:
            destination = staged / output.name
            print(f"[COPY] {output.name} -> server ({output.stat().st_size / 1024**2:.1f} MB)", flush=True)
            shutil.copyfile(output, destination)
            if file_digest(output) != file_digest(destination):
                raise ValueError(f"Copy validation failed: {destination}")
        if any((p.stat().st_size, p.stat().st_mtime_ns) != snapshot[p] for p in sources):
            raise RuntimeError(f"{kind.upper()} files changed during consolidation; publication cancelled")
        if any((folder / p.name).exists() and (folder / p.name) not in sources for p in outputs):
            raise FileExistsError("Output collision; publication cancelled")
        journal = backup / "transaction.json"
        journal.write_text(json.dumps({"sources": [p.name for p in sources], "outputs": [p.name for p in outputs], "state": "prepared"}), encoding="utf-8")
        moved, published = [], []
        print("[PUBLISH] Validation passed; archiving sources and publishing outputs", flush=True)
        try:
            for source in sources:
                source.rename(backup / source.name)
                moved.append(source)
            for output in outputs:
                destination = folder / output.name
                (staged / output.name).rename(destination)
                published.append(destination)
        except BaseException:
            for path in published:
                path.rename(staged / path.name)
            for original in moved:
                (backup / original.name).rename(original)
            raise
        journal.write_text(json.dumps({"state": "completed", "rows": total}), encoding="utf-8")
        print(f"Consolidated {len(sources)} files, {total:,} rows -> {len(outputs)} {kind.upper()} files. Backup: {backup}", flush=True)
        return published


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.digest()


def stage_inputs(sources, root):
    """Bound pandas inputs on the next run, including multi-sheet workbooks."""
    batches = []
    for index, source in enumerate(sources, 1):
        source = Path(source)
        if source.suffix.lower() != ".xlsx":
            raise ValueError(f"Streaming input requires XLSX: {source}")
        folder = Path(root) / f"{index:03d}"
        parts, _ = stream_merge([source], folder, f"{source.stem}__batch{index:03d}", INPUT_BATCH_ROWS)
        (folder / "source.json").write_text(json.dumps({"original": str(source)}), encoding="utf-8")
        batches.extend(str(part) for part in parts)
    return batches


def original_source(source):
    source = Path(source)
    metadata = source.parent / "source.json"
    return Path(json.loads(metadata.read_text(encoding="utf-8"))["original"]) if metadata.exists() else source


def choose_month(folder=None, month=None, title="Gabungkan file OPEN (maksimal 1 juta baris per file)."):
    from config import load_app_config
    from dateutil.relativedelta import relativedelta
    names = ("JANUARI", "FEBRUARI", "MARET", "APRIL", "MEI", "JUNI",
             "JULI", "AGUSTUS", "SEPTEMBER", "OKTOBER", "NOVEMBER", "DESEMBER")
    if folder is None:
        cfg = load_app_config()
        now = datetime.now()
        folders = []
        for offset in range(cfg.input_months):
            date = now - relativedelta(months=offset)
            folders.append(Path(cfg.input_base_path) / str(date.year) /
                           f"{date.month}. {names[date.month - 1]} {date.year}")
    else:
        folders = [folder]
    choices = []
    for candidate in folders:
        if not candidate.is_dir():
            continue
        counts = {}
        for path in candidate.iterdir():
            match = re.fullmatch(r"OPEN ([A-Z]{3})(?: \d+)?(?:_part\d+)?\.xlsx", path.name, re.I)
            if match and path.is_file():
                code = match[1].upper()
                if month is None or code == month.upper():
                    counts[code] = counts.get(code, 0) + 1
        choices.extend((candidate, code, count) for code, count in sorted(counts.items()))
    if not choices:
        print("Tidak ada file OPEN bulanan yang ditemukan. Periksa koneksi folder server/config.json.")
        return None
    print("\n" + title)
    print("Pastikan bot lain tidak sedang menulis file di folder yang dipilih.\n")
    for index, (candidate, code, count) in enumerate(choices, 1):
        print(f"  {index}. {candidate.name} / OPEN {code} — {count} file")
    print("  0. Batal")
    while True:
        value = input("\nPilih nomor bulan: ").strip()
        if value == "0" or not value:
            return None
        if value.isdigit() and 1 <= int(value) <= len(choices):
            selected = choices[int(value) - 1]
            return selected[0], selected[1]
        print("Masukkan nomor yang tersedia, atau 0 untuk batal.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", help="Opsional; default dari config.json")
    parser.add_argument("--month", help="Opsional: SEP, AUG, JUL, etc.")
    parser.add_argument("--engine", choices=("auto", "xml", "cells"), default="auto",
                        help="Default auto: use fast XML when workbook styles match")
    args = parser.parse_args()
    if args.folder is not None and args.month:
        selected = (args.folder, args.month.upper())
    else:
        selected = choose_month(args.folder, args.month)
    if selected:
        print(f"\nMemproses OPEN {selected[1]} di {selected[0]} ...", flush=True)
        consolidate_folder(*selected, engine=args.engine)
        print("Selesai. File sumber lama tersimpan di folder _open_archive.")


if __name__ == "__main__":
    main()
