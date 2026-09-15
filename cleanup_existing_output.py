"""Repair PERIODE and separate Invalid AWB in existing monthly OPEN/CLOSE files.

All other cell XML and all other XLSX package entries are preserved. Unsupported
workbooks stop the operation before any source is replaced. No deduplication.
"""
import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from consolidate_open import choose_month, file_digest, DiskStrings
from fast_open_xml import BLOCK, ROW_NUMBER, CELL_ADDRESS, FORMULA, UNSUPPORTED, metadata

SHEET = "xl/worksheets/sheet1.xml"
ROW = re.compile(rb'<row\b[^>]*?(?:/>|>.*?</row>)', re.S)
PERIOD = re.compile(r"^(0?[1-9]|1[0-2])(?:\.0)?\.([A-Za-z]+) (\d{4})(?:\.0)?$")
MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")
FILES = re.compile(r"(?:OPEN [A-Z]{3}(?: \d+)?(?:_part\d+)?|CLOSE \d+(?:_part\d+)?)\.xlsx", re.I)
NAMESPACE = re.compile(rb'xmlns:([\w.-]+)\s*=\s*("[^"]*"|\x27[^\x27]*\x27)')
AUTO_FILTER = re.compile(rb'<autoFilter\b[^>]*?(?:/>|>.*?</autoFilter>)', re.S)


def validate_footer(tail):
    unsupported = UNSUPPORTED.search(tail)
    if unsupported:
        raise ValueError(f"Worksheet feature {unsupported.group().decode()}> needs manual review; sources kept intact")
    # An empty AutoFilter only supplies dropdowns, not row-dependent criteria.
    # Keep it AND its original range verbatim, consistent with the unchanged
    # workbook _FilterDatabase name. Rows still fall inside that original range;
    # after partitioning it may extend over empty cells, which is valid Excel.
    filters = list(AUTO_FILTER.finditer(tail))
    if len(filters) > 1 or len(filters) != tail.count(b"<autoFilter"):
        raise ValueError("Unrecognized AutoFilter XML; sources kept intact")
    for match in filters:
        content = match.group().split(b">", 1)[1] if not match.group().endswith(b"/>") else b""
        if content.replace(b"</autoFilter>", b"").strip():
            raise ValueError("Active AutoFilter/sort criteria need manual review; sources kept intact")


def namespace_context(xml):
    """Capture inherited prefixed declarations, without rewriting source XML."""
    return {match[1]: match[0] for match in NAMESPACE.finditer(xml)}


def parse_fragment(xml, namespaces=None):
    # Rows/cells are fragments, so Excel's x14ac/xr attributes need declarations
    # inherited from worksheet/row ancestors. The wrapper is for reading only.
    declarations = b" ".join((namespaces or {}).values())
    return ET.fromstring(b"<context " + declarations + b">" + xml + b"</context>")[0]


@contextmanager
def shared_strings(archive):
    """Resolve only needed strings using a bounded-cache, disk-backed index."""
    if "xl/sharedStrings.xml" not in archive.namelist():
        yield None
        return
    scratch = Path(__file__).resolve().parent / "temp" / "output_cleanup"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="strings-", dir=scratch) as directory:
        strings = DiskStrings(Path(directory) / "strings.sqlite")
        try:
            strings.db.execute("CREATE TABLE rich (id INTEGER PRIMARY KEY)")
            print("  Indexing shared strings on disk...", flush=True)
            with archive.open("xl/sharedStrings.xml") as stream:
                events = ET.iterparse(stream, events=("start", "end"))
                _, root = next(events)
                index = 0
                for event, element in events:
                    if event == "end" and element.tag.endswith("}si"):
                        texts = element.findall("{*}t") + element.findall("{*}r/{*}t")
                        value = "".join(node.text or "" for node in texts)
                        strings.db.execute("INSERT INTO strings VALUES (?, ?)", (index, value))
                        if len(element) != 1 or not element[0].tag.endswith("}t"):
                            strings.db.execute("INSERT INTO rich VALUES (?)", (index,))
                        index += 1
                        root.clear()
                strings.db.commit()
            yield strings
        finally:
            strings.close()


def chunks(stream):
    """Preserve the worksheet preamble/footer and stream rows without cell objects."""
    buffer = b""
    while b"<sheetData>" not in buffer:
        data = stream.read(BLOCK)
        if not data or len(buffer) > 2 * BLOCK:
            raise ValueError("Unsupported/empty worksheet structure")
        buffer += data
    prefix, buffer = buffer.split(b"<sheetData>", 1)
    if UNSUPPORTED.search(prefix):
        raise ValueError("Unsupported worksheet features")
    # Excel can infer the new used range after rows are partitioned.
    yield "prefix", re.sub(rb'<dimension\b[^>]*/>', b'', prefix) + b"<sheetData>"
    while True:
        consumed = 0
        for match in ROW.finditer(buffer):
            if buffer[consumed:match.start()].strip():
                raise ValueError("Unexpected XML between worksheet rows")
            yield "row", match.group()
            consumed = match.end()
        buffer = buffer[consumed:]
        if b"</sheetData>" in buffer:
            before, tail = buffer.split(b"</sheetData>", 1)
            if before.strip():
                raise ValueError("Unparsed row XML")
            tail = b"</sheetData>" + tail + stream.read(4 * BLOCK)
            if stream.read(1):
                raise ValueError("Worksheet footer too large")
            validate_footer(tail)
            yield "footer", tail
            return
        if len(buffer) > 32 * 1024 * 1024:
            raise ValueError("XML row exceeds safe buffer size")
        data = stream.read(BLOCK)
        if not data:
            raise ValueError("Truncated worksheet")
        buffer += data


def cell_text(cell, strings=None):
    if cell.get("t") == "inlineStr":
        return "".join(node.text or "" for node in cell.iter("t"))
    if cell.get("t") == "s":
        if strings is None:
            raise ValueError("Shared string table missing")
        return strings[int(cell.findtext("v"))]
    return cell.findtext("v", "")


def columns(header, strings=None, namespaces=None):
    namespaces = dict(namespaces or {})
    namespaces.update(namespace_context(header.split(b">", 1)[0]))
    mapping = {}
    for cell in parse_fragment(header, namespaces):
        name = cell_text(cell, strings)
        if name in ("PERIODE", "STATUS_POD_UPDATE"):
            if name in mapping:
                raise ValueError(f"Duplicate column: {name}")
            mapping[name] = re.sub(r"\d+$", "", cell.get("r", ""))
    if set(mapping) != {"PERIODE", "STATUS_POD_UPDATE"}:
        raise ValueError("PERIODE / STATUS_POD_UPDATE column missing")
    patterns = {name: re.compile(rb'<c\b[^>]*\br="' + col.encode() + rb'\d+"[^>]*?(?:/>|>.*?</c>)', re.S)
                for name, col in mapping.items()}
    patterns["_namespaces"] = dict(namespaces)
    return patterns


def transform(row, patterns, strings=None):
    if FORMULA.search(row):
        raise ValueError("Formula found; source kept intact")
    namespaces = dict(patterns.get("_namespaces", {}))
    namespaces.update(namespace_context(row.split(b">", 1)[0]))
    status = patterns["STATUS_POD_UPDATE"].search(row)
    invalid = status is not None and cell_text(parse_fragment(status.group(), namespaces), strings).strip() == "Invalid AWB"
    match = patterns["PERIODE"].search(row)
    changed = 0
    if match:
        cell = parse_fragment(match.group(), namespaces)
        value = cell_text(cell, strings)
        period = PERIOD.fullmatch(value)
        if period and ".0" in value and period[2] == MONTHS[int(period[1]) - 1]:
            corrected = f"{int(period[1])}.{period[2]} {period[3]}"
            if value != corrected:
                if cell.get("t") == "s":
                    index = int(cell.findtext("v"))
                    if strings.db.execute("SELECT 1 FROM rich WHERE id=?", (index,)).fetchone():
                        raise ValueError("PERIODE rich shared text requires manual review")
                    # Keep the original shared-string table byte-for-byte, since
                    # other columns can reference the same entry. Convert only
                    # this corrected cell to plain inline text, keeping its style.
                    replacement = re.sub(rb'\bt="s"', b't="inlineStr"', match.group(), count=1)
                    replacement, replaced = re.subn(rb'<v>\d+</v>', b'<is><t>' + corrected.encode() + b'</t></is>', replacement, count=1)
                    if replaced != 1:
                        raise ValueError("Unsupported shared-string cell XML")
                    return row[:match.start()] + replacement + row[match.end():], invalid, 1
                # Restrict the change to one plain-text node; don't flatten rich text.
                texts = list(cell.iter("t"))
                if cell.get("t") != "inlineStr" or len(texts) != 1 or texts[0].text != value:
                    raise ValueError("PERIODE rich/non-inline text requires manual review")
                old_text = re.search(rb'(<t(?:\s[^>]*)?>)(.*?)(</t>)', match.group(), re.S)
                if old_text is None:
                    raise ValueError("PERIODE text node not found")
                replacement = match.group()[:old_text.start(2)] + corrected.encode() + match.group()[old_text.end(2):]
                row = row[:match.start()] + replacement + row[match.end():]
                changed = 1
    return row, invalid, changed


def address(row, index):
    return CELL_ADDRESS.sub(rb'\g<1>' + str(index).encode() + rb'\g<2>', row)


def repair_file(source, output, blank):
    info, reason = metadata(source, allow_shared_strings=True)
    if info is None:
        raise ValueError(f"{source.name}: unsupported workbook ({reason}); no source replaced")
    counts = dict(total=0, kept=0, blank=0, periode=0)
    last = time.monotonic()
    with ExitStack() as stack:
        zin = stack.enter_context(ZipFile(source))
        strings = stack.enter_context(shared_strings(zin))
        outputs = [stack.enter_context(ZipFile(p, "w", ZIP_DEFLATED, compresslevel=1)) for p in (output, blank)]
        # Copy every non-worksheet package entry, including styles/theme/metadata.
        for name in zin.namelist():
            if name != SHEET:
                for zout in outputs:
                    with zin.open(name) as src, zout.open(name, "w", force_zip64=True) as dest:
                        shutil.copyfileobj(src, dest, BLOCK)
        sheets = [stack.enter_context(z.open(SHEET, "w", force_zip64=True)) for z in outputs]
        stream = stack.enter_context(zin.open(SHEET))
        patterns = None
        namespaces = {}
        previous = 0
        for kind, xml in chunks(stream):
            if kind != "row":
                if kind == "prefix":
                    namespaces = namespace_context(re.search(rb'<worksheet\b[^>]*>', xml).group())
                for sheet in sheets:
                    sheet.write(xml)
                continue
            number = ROW_NUMBER.search(xml)
            if number is None or int(number[1]) <= previous:
                raise ValueError("Missing/non-increasing source row number")
            current = int(number[1])
            if patterns is None:
                if current != 1 or FORMULA.search(xml):
                    raise ValueError("Expected plain header in row 1")
                patterns = columns(xml, strings, namespaces)
                for sheet in sheets:
                    sheet.write(xml)
            else:
                # Explicitly retain implicit blank rows in the main file.
                for _ in range(previous + 1, current):
                    counts["kept"] += 1
                    counts["total"] += 1
                    sheets[0].write(f'<row r="{counts["kept"] + 1}"></row>'.encode())
                repaired, invalid, changed = transform(xml, patterns, strings)
                key = "blank" if invalid else "kept"
                counts[key] += 1
                counts["total"] += 1
                counts["periode"] += changed
                sheets[int(invalid)].write(address(repaired, counts[key] + 1))
            previous = current
            if time.monotonic() - last >= 5:
                print(f"  {source.name}: {counts['total']:,} rows; PERIODE {counts['periode']:,}; Invalid AWB {counts['blank']:,}", flush=True)
                last = time.monotonic()
    verify(source, output, blank, counts)
    return counts


def row_iterator(archive, structure=None):
    with archive.open(SHEET) as stream:
        for kind, xml in chunks(stream):
            if kind == "row":
                yield xml
            elif structure is not None:
                structure[kind] = xml


def entry_digest(archive, name):
    digest = hashlib.sha256()
    with archive.open(name) as stream:
        for data in iter(lambda: stream.read(BLOCK), b""):
            digest.update(data)
    return digest.digest()


def verify(source, output, blank, counts):
    print(f"[VERIFY] {source.name}: compare every row and every unchanged XLSX entry", flush=True)
    with ExitStack() as stack:
        original, kept, invalid = [stack.enter_context(ZipFile(p)) for p in (source, output, blank)]
        strings = stack.enter_context(shared_strings(original))
        for candidate in (kept, invalid):
            if set(candidate.namelist()) != set(original.namelist()):
                raise ValueError("XLSX package entries changed")
            for name in original.namelist():
                if name != SHEET and entry_digest(original, name) != entry_digest(candidate, name):
                    raise ValueError(f"Unintended XLSX metadata/style change: {name}")
        frames = [{}, {}, {}]
        left, right = row_iterator(kept, frames[1]), row_iterator(invalid, frames[2])
        inputs = row_iterator(original, frames[0])
        header = next(inputs)
        if next(left, None) != header or next(right, None) != header:
            raise ValueError("Header/column format changed")
        namespaces = namespace_context(re.search(rb'<worksheet\b[^>]*>', frames[0]["prefix"]).group())
        patterns = columns(header, strings, namespaces)
        seen = [0, 0]
        previous = 1
        for row in inputs:
            current = int(ROW_NUMBER.search(row)[1])
            for _ in range(previous + 1, current):
                seen[0] += 1
                expected = f'<row r="{seen[0] + 1}"></row>'.encode()
                if next(left, None) != expected:
                    raise ValueError("Blank source row lost")
            repaired, is_invalid, _ = transform(row, patterns, strings)
            side = int(is_invalid)
            seen[side] += 1
            if next(right if is_invalid else left, None) != address(repaired, seen[side] + 1):
                raise ValueError(f"Unexpected cell/value/style change at original row {current}")
            previous = current
        if next(left, None) is not None or next(right, None) is not None:
            raise ValueError("Extra output rows found")
        if frames[0] != frames[1] or frames[0] != frames[2]:
            raise ValueError("Worksheet layout/column formatting changed")
        if seen != [counts["kept"], counts["blank"]] or sum(seen) != counts["total"]:
            raise ValueError("Row totals differ")


def clean_folder(folder, check=False):
    folder = Path(folder).resolve()
    for journal in (folder / "_cleanup_archive").glob("*/transaction.json"):
        if json.loads(journal.read_text(encoding="utf-8")).get("state") not in ("completed", "rolled_back"):
            raise RuntimeError(f"Unfinished cleanup; inspect backups/journal before retry: {journal}")
    if check:
        return _clean_folder(folder, check=True)
    lock = folder / ".cleanup_existing_output.lock"
    # A crash intentionally leaves this marker to prevent unsafe automatic retries.
    with lock.open("x", encoding="utf-8") as marker:
        marker.write(f"pid={os.getpid()}\n")
    try:
        return _clean_folder(folder)
    finally:
        lock.unlink()


def _clean_folder(folder, check=False):
    sources = sorted(p for p in folder.iterdir() if p.is_file() and FILES.fullmatch(p.name))
    if not sources:
        raise ValueError(f"No standard OPEN/CLOSE files: {folder}")
    scratch_root = Path(__file__).resolve().parent / "temp" / "output_cleanup"
    scratch_root.mkdir(parents=True, exist_ok=True)
    plans = []
    totals = dict(total=0, kept=0, blank=0, periode=0)
    with tempfile.TemporaryDirectory(prefix="repair-", dir=scratch_root) as scratch:
        for index, source in enumerate(sources, 1):
            print(f"[REPAIR {index}/{len(sources)}] {source.name}", flush=True)
            before = file_digest(source)
            output = Path(scratch) / f"{index}_main.xlsx"
            blank = Path(scratch) / f"{index}_blank.xlsx"
            try:
                counts = repair_file(source, output, blank)
            except ValueError as error:
                raise ValueError(f"{source.name}: {error}") from error
            if file_digest(source) != before:
                raise RuntimeError(f"Source changed during repair: {source}")
            for key in totals:
                totals[key] += counts[key]
            if counts["blank"] or counts["periode"]:
                plans.append((source, before, output, blank, counts))
        print(f"Verified: {totals['total']:,} rows = {totals['kept']:,} retained + {totals['blank']:,} BLANK; PERIODE fixed {totals['periode']:,}", flush=True)
        if check or not plans:
            print("Preview only; no server files changed." if check else "No corrections needed.")
            return totals
        publish(folder, plans, totals)
    return totals


def publish(folder, plans, totals):
    archive = folder / "_cleanup_archive" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    archive.mkdir(parents=True)
    staged = archive / "staged"
    staged.mkdir()
    operations = []
    reserved = set()
    for index, (source, before, output, blank, counts) in enumerate(plans, 1):
        backup = archive / source.name
        shutil.copy2(source, backup)
        if file_digest(backup) != before:
            raise RuntimeError(f"Backup/source changed: {source}")
        pairs = [(output, source, backup)]
        if counts["blank"]:
            blank_dir = folder / "BLANK"
            blank_dir.mkdir(exist_ok=True)
            number = 0
            while True:
                target = blank_dir / ("BLANK.xlsx" if number == 0 else f"BLANK {number}.xlsx")
                if not target.exists() and target not in reserved:
                    break
                number += 1
            reserved.add(target)
            pairs.append((blank, target, None))
        for local, target, original in pairs:
            incoming = staged / f"{index}_{local.name}"
            shutil.copyfile(local, incoming)
            if file_digest(incoming) != file_digest(local):
                raise RuntimeError(f"Server copy verification failed: {target}")
            operations.append({"target": str(target), "incoming": str(incoming), "backup": str(original) if original else None})
    for source, before, *_ in plans:
        if file_digest(source) != before:
            raise RuntimeError(f"Source changed before publication: {source}")
    journal = archive / "transaction.json"
    record = {"state": "prepared", "counts": totals, "operations": operations}
    journal.write_text(json.dumps(record, indent=2), encoding="utf-8")
    applied = []
    try:
        for operation in operations:
            target = Path(operation["target"])
            if operation["backup"] is None and target.exists():
                raise FileExistsError(f"BLANK file appeared during repair: {target}")
            os.replace(operation["incoming"], target)
            applied.append(operation)
        record["state"] = "completed"
        journal.write_text(json.dumps(record, indent=2), encoding="utf-8")
    except BaseException:
        errors = []
        for operation in reversed(applied):
            try:
                if operation["backup"]:
                    shutil.copyfile(operation["backup"], operation["incoming"])
                    os.replace(operation["incoming"], operation["target"])
                else:
                    os.replace(operation["target"], operation["incoming"])
            except BaseException as error:
                errors.append(f"{operation['target']}: {error}")
        record["state"] = "recovery_required" if errors else "rolled_back"
        record["rollback_errors"] = errors
        journal.write_text(json.dumps(record, indent=2), encoding="utf-8")
        if errors:
            print(f"Recovery required. Do not rerun; original backups and journal: {archive}", flush=True)
        raise
    print(f"Cleanup completed. Original files: {archive}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", help="Optional monthly folder")
    parser.add_argument("--check", action="store_true", help="Preview/verify only; do not replace server files")
    args = parser.parse_args()
    folder = args.folder
    if folder is None:
        selected = choose_month(title="Perbaiki PERIODE dan pisahkan Invalid AWB (OPEN/CLOSE).")
        if selected is None:
            return
        folder = selected[0]
    print("Cleanup: PERIODE + Invalid AWB only. Close other writers to this month folder.", flush=True)
    clean_folder(folder, check=args.check)


if __name__ == "__main__":
    main()
