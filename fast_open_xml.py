"""Fast bounded-memory merge for plain XLSX files with identical style tables.

Cell payloads/style IDs are copied verbatim; only row addresses change. Output
sheet XML is verified byte-for-byte by streaming SHA256 (ZIP CRC is also checked).
Unsupported workbook features use the general consolidation path instead.
"""
import hashlib
from io import BytesIO
from pathlib import Path
import re
import time
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from openpyxl import Workbook
from openpyxl.utils.datetime import CALENDAR_MAC_1904

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
BLOCK = 2 * 1024 * 1024
ROW = re.compile(rb'<row\b[^>]*(?:/>|>.*?</row>)', re.S)
CELL_ADDRESS = re.compile(rb'(<(?:row|c)\b[^>]*?\br="[A-Z]*)\d+(")')
ROW_NUMBER = re.compile(rb'^<row\b[^>]*?\br="(\d+)"')
FORMULA = re.compile(rb'<(?:\w+:)?f(?:\s|/?>)')
UNSUPPORTED = re.compile(rb'<(?:mergeCells|conditionalFormatting|hyperlinks|drawing|tableParts|extLst|dataValidations)\b')


def metadata(path, allow_shared_strings=False):
    with ZipFile(path) as archive:
        names = archive.namelist()
        if "xl/sharedStrings.xml" in names and not allow_shared_strings:
            return None, "shared strings"
        if any(name.startswith(("xl/tables/", "xl/drawings/", "xl/externalLinks/")) for name in names):
            return None, "tables/drawings/external links"
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        sheets = workbook.find(f"{{{NS}}}sheets")
        if len(sheets) != 1 or "xl/worksheets/sheet1.xml" not in names:
            return None, "multiple/nonstandard worksheets"
        relationship_id = sheets[0].get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        target = next((rel.get("Target") for rel in relationships if rel.get("Id") == relationship_id), None)
        if target not in ("/xl/worksheets/sheet1.xml", "worksheets/sheet1.xml"):
            return None, "nonstandard worksheet target"
        if "xl/worksheets/_rels/sheet1.xml.rels" in names:
            return None, "worksheet relationships"
        props = workbook.find(f"{{{NS}}}workbookPr")
        date1904 = props is not None and props.get("date1904") in ("1", "true")
        with archive.open("xl/worksheets/sheet1.xml") as sheet:
            start = sheet.read(8192)
        root_tag = re.search(rb'<worksheet\b[^>]*>', start)
        if root_tag is None or not re.search(rb'\sxmlns=["\x27]' + re.escape(NS.encode()) + rb'["\x27]', root_tag.group()):
            return None, "nonstandard XML namespaces"
        return (archive.read("xl/styles.xml"),
                archive.read("xl/theme/theme1.xml") if "xl/theme/theme1.xml" in names else None,
                date1904), None


def eligible(sources):
    first = None
    for path in sources:
        info, reason = metadata(path)
        if info is None:
            return False, f"{Path(path).name}: {reason}"
        if first is None:
            first = info
        elif info != first:
            return False, f"{Path(path).name}: different styles/theme/date system"
    return bool(first), ""


def worksheet_rows(stream):
    """Yield (prefix, None), then (None, row), with bounded XML buffering."""
    buffer = b""
    while b"<sheetData>" not in buffer:
        data = stream.read(BLOCK)
        if not data:
            raise ValueError("Missing sheetData / empty worksheet")
        buffer += data
        if len(buffer) > 2 * BLOCK:
            raise ValueError("Worksheet preamble too large for fast merge")
    prefix, buffer = buffer.split(b"<sheetData>", 1)
    if UNSUPPORTED.search(prefix):
        raise ValueError("Unsupported worksheet formatting")
    # Dimensions are optional and the input range is no longer correct.
    prefix = re.sub(rb'<dimension\b[^>]*/>', b'', prefix)
    yield prefix + b"<sheetData>", None
    while True:
        consumed = 0
        for match in ROW.finditer(buffer):
            if buffer[consumed:match.start()].strip():
                raise ValueError("Unexpected XML between rows")
            yield None, match.group()
            consumed = match.end()
        buffer = buffer[consumed:]
        if b"</sheetData>" in buffer:
            before, tail = buffer.split(b"</sheetData>", 1)
            if before.strip():
                raise ValueError("Unparsed worksheet row")
            # Read to EOF to verify the input ZIP CRC, checking supported footer.
            while True:
                if UNSUPPORTED.search(tail):
                    raise ValueError("Unsupported worksheet features; source kept intact")
                data = stream.read(BLOCK)
                if not data:
                    break
                tail = tail[-512:] + data
            return
        if len(buffer) > 32 * 1024 * 1024:
            raise ValueError("Single XML row exceeds 32 MB")
        data = stream.read(BLOCK)
        if not data:
            raise ValueError("Truncated worksheet XML")
        buffer += data


def header_values(row):
    root = ET.fromstring(row)
    values = []
    for cell in root:
        reference = re.sub(r"\d+$", "", cell.get("r", ""))
        if cell.get("t") == "inlineStr":
            value = "".join(node.text or "" for node in cell.iter("t"))
        else:
            value = cell.findtext("v")
        values.append((reference, value))
    return values


def merge(sources, target_dir, base_name, limit=1_000_000):
    sources = [Path(p) for p in sources]
    if not 1 <= limit <= 1_000_000:
        raise ValueError("Row limit must be between 1 and 1,000,000")
    ok, reason = eligible(sources)
    if not ok:
        raise ValueError(f"Fast XML path unavailable: {reason}")
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    styles, theme, date1904 = metadata(sources[0])[0]
    # The tiny workbook skeleton need not touch disk (Windows scanners can
    # briefly lock a newly written file and prevent immediate deletion).
    skeleton = BytesIO()
    wb = Workbook(write_only=True)
    wb.create_sheet("OPEN")
    if date1904:
        wb.epoch = CALENDAR_MAC_1904
    wb.save(skeleton)
    skeleton.seek(0)
    with ZipFile(skeleton) as package:
        entries = {name: package.read(name) for name in package.namelist()
                   if name not in ("xl/worksheets/sheet1.xml", "xl/styles.xml")}
    skeleton.close()
    entries["xl/styles.xml"] = styles
    if theme:
        entries["xl/theme/theme1.xml"] = theme
    parts = []
    output_zip = output_sheet = None
    digest = None
    count = total = 0
    header = expected_header = prefix = None
    started = last_progress = time.monotonic()

    def write(data):
        digest.update(data)
        output_sheet.write(data)

    def finish():
        nonlocal output_zip, output_sheet
        if output_zip is None:
            return
        write(b"</sheetData></worksheet>")
        output_sheet.close()
        output_zip.close()
        output_sheet = output_zip = None
        parts.append((path, count, digest.hexdigest()))
        print(f"  Written {path.name}: {count:,} rows; verifying after merge", flush=True)

    try:
        for number, source in enumerate(sources, 1):
            print(f"[XML {number}/{len(sources)}] Reading {source.name}", flush=True)
            source_count = 0
            with ZipFile(source) as archive, archive.open("xl/worksheets/sheet1.xml") as stream:
                rows = worksheet_rows(stream)
                current_prefix, _ = next(rows)
                _, current_header = next(rows)
                if current_header is None or FORMULA.search(current_header):
                    raise ValueError("Formula found in header")
                header_number = ROW_NUMBER.search(current_header)
                if header_number is None or header_number[1] != b"1":
                    raise ValueError("Header must be row 1")
                if header is None:
                    header, expected_header, prefix = current_header, header_values(current_header), current_prefix
                elif header_values(current_header) != expected_header:
                    raise ValueError(f"Column mismatch: {source}")
                previous = 1
                for _, row in rows:
                    match = ROW_NUMBER.search(row)
                    if match is None or int(match[1]) <= previous:
                        raise ValueError("Missing/non-increasing row number")
                    current = int(match[1])
                    if FORMULA.search(row):
                        raise ValueError(f"Formula found: {source.name}, row {current}")
                    # Preserve implicit blank rows; do not silently change row count.
                    for original_number in range(previous + 1, current + 1):
                        if output_zip is None:
                            path = target_dir / (f"{base_name}.xlsx" if not parts else f"{base_name} {len(parts) + 1}.xlsx")
                            output_zip = ZipFile(path, "w", ZIP_DEFLATED, compresslevel=1, allowZip64=True)
                            for name, data in entries.items():
                                output_zip.writestr(name, data)
                            output_sheet = output_zip.open("xl/worksheets/sheet1.xml", "w", force_zip64=True)
                            digest = hashlib.sha256()
                            count = 0
                            write(prefix)
                            write(header)
                        target = str(count + 2).encode()
                        if original_number == current:
                            # Match only row/cell address attributes, never text values or style IDs.
                            updated = CELL_ADDRESS.sub(rb'\g<1>' + target + rb'\g<2>', row)
                        else:
                            updated = b'<row r="' + target + b'"></row>'
                        write(updated)
                        count += 1
                        total += 1
                        source_count += 1
                        if count == limit:
                            finish()
                    previous = current
                    now = time.monotonic()
                    if now - last_progress >= 5:
                        print(f"  {source_count:,} rows from this file; {total:,} total; elapsed {now - started:.0f}s", flush=True)
                        last_progress = now
            print(f"  Read complete: {source_count:,} rows", flush=True)
        finish()
    finally:
        if output_sheet:
            output_sheet.close()
        if output_zip:
            output_zip.close()
    if not parts:
        raise ValueError("No data rows found; sources left intact")
    for path, rows, expected in parts:
        print(f"[VERIFY] {path.name} ({rows:,} rows)", flush=True)
        actual = hashlib.sha256()
        with ZipFile(path) as archive, archive.open("xl/worksheets/sheet1.xml") as stream:
            for block in iter(lambda: stream.read(BLOCK), b""):
                actual.update(block)
        if actual.hexdigest() != expected:
            raise ValueError(f"XML checksum verification failed: {path}")
    print(f"XML merge verified: {total:,} rows, {len(parts)} files, {time.monotonic() - started:.1f}s", flush=True)
    return [part[0] for part in parts], total
