# Bot Update DB DS

Automation pipeline for querying AWB status from APEX, processing AWB/RT/FW status logic, and generating OPEN/CLOSE output templates.

## What this repo does

This project runs an end-to-end process:

1. Discover recent source files (OPEN/LOAD) from network folders.
2. Extract AWB numbers and query APEX in chunks.
3. Build processed AWB status output.
4. Follow RT references, then FW references, then RT-from-FW.
5. Merge AWB + RT data into template outputs.
6. Save OPEN/CLOSE result files near source files.
7. Archive original source files into daily archive folders.

After template generation, OPEN outputs and the current run's CLOSE outputs
are consolidated in each destination folder, with at most 1,000,000 data rows
per file. Historical CLOSE files remain separate. CLOSE originals are retained
under `_close_archive/<timestamp>/` after the merged files and network copies
pass integrity verification. This also applies to `resume_step6.py`.

Main entry point: `update_db.py`

APEX processing uses each original input file directly, without staging it into
25,000-row Excel batches. AWB upload CSV chunks still follow the configured
`chunk_size`. Final OPEN/CLOSE consolidation remains enabled.

## Workflow summary

The main script in `update_db.py` executes these steps:

- Step 1: Process AWB
  - Collect input files from recent month folders.
  - Query APEX per source file.
  - Build `processed_status.csv` files in `data/status/`.
  - Collect RT numbers from rows with `Status_Update == RU Origin`.

- Step 2: Query RT
  - Query RT numbers and extract FW numbers (`NO_CNOTE_FW`).

- Step 3: Query FW
  - Query FW numbers and extract more RT numbers (`CONNOTE_RETURN_RT`).

- Step 4: Query RT from FW
  - Query the RT numbers found from FW.

- Step 5: Process RT
  - Build processed RT status (`processed_status_rt_data.csv`).

- Step 6: Generate template outputs
  - Recover missing AWB rows if needed.
  - Generate OPEN/CLOSE Excel files by status and period.
  - Archive original source files under `data/archive/<ddmmyy>/<MON>/`.

## Repository structure

Important files:

- `update_db.py`: orchestration and pipeline control.
- `apex_query.py`: upload/query/download loop for APEX.
- `apex_ops.py`: Selenium browser operations for APEX pages.
- `process_status.py`: main AWB status logic.
- `process_status_rt.py`: RT status logic.
- `process_template.py`: final template assembly and output columns.
- `template_saver.py`: OPEN/CLOSE file naming and write logic.
- `get_open_file.py`: source file discovery and folder utilities.
- `logger.py`: dual stdout + logfile writer.
- `result_checker.py`: compare status column between two files.
- `run_update_db.bat`: Windows launcher for scheduled/manual runs.

Working folders:

- `data/status/`, `data/rt/`, `data/fw/`, `data/result_query/`: intermediate outputs.
- `data/archive/`: archived original source files.
- `temp/`: trackers, merged files, and temporary upload/download staging.

## Requirements

- Windows OS (project uses Windows-style paths and batch launcher).
- Python 3.10+ recommended.
- Google Chrome installed.
- Compatible ChromeDriver available in PATH or managed by your Selenium setup.
- Access to required network shares (UNC paths used in code).

Python packages used by this repo:

- pandas
- numpy
- openpyxl
- selenium
- requests
- python-dateutil
- pywin32

## Setup

1. Create and activate virtual environment.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install dependencies.

```powershell
pip install pandas numpy openpyxl selenium requests python-dateutil pywin32
```

3. Create runtime config from template:

```powershell
copy config.example.json config.json
```

4. Edit `config.json` and set:

- reference files (`table_reference`, `status_pod_excel_path`, `posisi_file`, `hub_file`)
- input discovery path (`input_base_path`)
- APEX credentials (`apex_username`, `apex_password`)
- optional runtime settings (chunk size, workers, archive retention, headless mode, APEX wait minutes)

Environment variables can override any config value at runtime (see Configuration section).

## How to run

Run directly:

```powershell
python update_db.py
```

Or use batch file:

```powershell
run_update_db.bat
```

Notes:

- `run_update_db.bat` uses `BOT_PYTHON_EXE` when set, otherwise falls back to `python`.
- Script writes logs to `temp/tracker/log.txt`.
- On each run start, log entries older than `log_retention_days` (default 7) are removed.
- To prune without starting a pipeline run: `python logger.py` (optional path and days: `python logger.py temp\tracker\log.txt 7`).

## Configuration points

Configuration is centralized in `config.py` and loaded from:

1. Environment variables (highest priority)
2. `config.json` (default path, optional)

Use `BOT_CONFIG_FILE` to point to a different JSON config file path.

Supported environment variables:

- `BOT_TABLE_REFERENCE`
- `BOT_STATUS_POD_FILE`
- `BOT_POSISI_FILE`
- `BOT_HUB_FILE`
- `BOT_INPUT_BASE_PATH`
- `BOT_INPUT_MONTHS`
- `BOT_CHUNK_SIZE`
- `BOT_STEP1_MAX_WORKERS`
- `BOT_ARCHIVE_RETENTION_DAYS`
- `BOT_LOG_RETENTION_DAYS`
- `BOT_APEX_HOSTS` (comma-separated, example: `ccc01,ccc02,ccc03,ccc04`)
- `BOT_APEX_USERNAME`
- `BOT_APEX_PASSWORD`
- `BOT_APEX_HEADLESS` (`true`/`false`)
- `BOT_APEX_MAX_REPORT_AGE_MINUTES` (umur report di kolom Created Date APEX sebelum di-upload ulang; default 75)
- `BOT_APEX_PER_FILE_DOWNLOAD_TIMEOUT_MINUTES` (batas tunggu panen per file sejak harvest dimulai; default 60)
- `BOT_PYTHON_EXE` (used by `run_update_db.bat`)

Optional JSON keys for the same APEX wait limits:

- `apex_max_report_age_minutes`
- `apex_per_file_download_timeout_minutes`

## Output artifacts

Typical outputs generated by the pipeline:

- `data/status/* processed_status.csv`
- `data/result_query/processed_status_rt_data.csv`
- OPEN/CLOSE Excel output files saved near each source file location
- archived source files in `data/archive/`

## Utility: compare status between two files

Use `result_checker.py` to compare a status column by AWB between two files.

Example:

```powershell
python result_checker.py file1.xlsx file2.xlsx mismatch_output.csv --verbose
```

## Operational cautions

- The process depends on network-share availability and APEX page stability.
- Headless Selenium mode is controlled by `apex_headless` / `BOT_APEX_HEADLESS`.

## Troubleshooting

- No input files found:
  - Verify network share access and month-folder naming convention expected by `get_open_file.py`.

- Upload/download loop keeps retrying:
  - Check APEX host availability and response pages.
  - Verify downloaded CSV format and AWB column consistency.

- Chrome/Selenium errors:
  - Ensure Chrome and ChromeDriver compatibility.
  - Confirm driver can run in headless mode on the host machine.

- Permission errors on file move/delete:
  - Close any open Excel/CSV files that may lock paths.

## Suggested next improvements

### OPEN consolidation and bounded input batches

After successful template generation, the pipeline consolidates standard monthly
OPEN files into `OPEN SEP.xlsx`, `OPEN SEP 2.xlsx`, etc., with at most 1,000,000
data rows plus a header per file. All data sheets must have the same columns.
RECOVERY and CLOSE files are not included. No rows are deduplicated during merging.

The default `auto` engine uses direct XML streaming for plain single-sheet files
with identical styles/themes/date systems and no shared-string table. Cell payloads
and style IDs remain unchanged; row addresses are adjusted, and worksheet SHA256
and ZIP CRC verify the written data without rebuilding Python cell objects.
Compression level 1 trades somewhat larger output files for faster writing.
Progress is shown every five seconds while reading, then per verification/copy stage.
`--engine xml` requires the fast path; `--engine cells` selects the compatibility path.

The compatibility engine streams values and styles, then verifies them by reading
each output again. Shared strings use a temporary SQLite database instead of an in-memory list.
Column widths and frozen panes follow the source at each output boundary.
Formula cells or incompatible headers/themes stop publication. Workbook objects
such as charts, tables, conditional formatting, and custom individual row heights
are not copied; this is intended for the bot's plain tabular OPEN outputs.

Outputs are built under the repo's `temp/consolidation` directory (drive D, not
the system TEMP on C) and copied/verified on the destination share before
replacement. Original files remain in `<month folder>/_open_archive/<timestamp>`.
These backups are intentionally retained; disk space is needed for source, staging,
uncompressed worksheet temporary files, and outputs. Do not consolidate while another
process is writing the same monthly files. An interrupted publication has a
`transaction.json` and recoverable originals in that archive directory.

Manual use (per month):

Double-click `run_consolidate_open.bat`, or run `python consolidate_open.py`
without arguments, then choose the month number. Folders are discovered using
`input_base_path` and `input_months` from the bot configuration. Enter 0 to cancel.
Explicit arguments remain available for automation:

```powershell
python consolidate_open.py "\\192.168.9.72\2026\9. SEPTEMBER 2026" --month SEP
```

Fresh pipeline runs stream Excel input into local batches of 25,000 rows before
pandas processing. Resume retains these batches and their original-source mapping.
This bounds the AWB processing units; RT/FW/reference processing still has its own
memory requirements. Existing legacy resume artifacts are not automatically repartitioned.

Synthetic memory check (optional development dependency: psutil):

```powershell
python tests/benchmark_consolidate.py 100000
```

## Repair existing monthly outputs

Double-click `run_cleanup_existing_output.bat`, or run
`python cleanup_existing_output.py` and select a month number. Close Excel and
stop bots that write to that monthly folder before starting.

The standalone repair processes standard OPEN/CLOSE files in the month folder:

- Corrects malformed numeric components in PERIODE, e.g.
  `9.0.September 2026.0` to `9.September 2026`, without recalculating dates.
- Moves rows whose STATUS_POD_UPDATE is `Invalid AWB` to `BLANK/BLANK.xlsx`,
  or `BLANK 1.xlsx`, etc. Existing BLANK files remain untouched. Each source has
  its own BLANK output so its styles are preserved; no merging or deduplication.

Other cell values/types, column order, row styles/heights, column widths and
non-worksheet XLSX entries are preserved. Only row/cell addresses and the used
range change as rows move. Streaming XML avoids loading whole workbooks into RAM.
Shared strings are indexed on disk with a bounded memory cache; the original
shared-string table stays unchanged. Only corrected PERIODE cells become inline
text, retaining their cell style. Rich-text PERIODE corrections are rejected to
avoid losing run formatting. Files with formulas or unsupported worksheet features are rejected
before any source is replaced, rather than converted with possible formatting loss.
Plain AutoFilter dropdowns are preserved verbatim, including their original range
and workbook filter name. After rows move, that range can include empty rows;
no filter settings are rewritten. Active filter criteria/sorting remain unsupported.

Every output row and unchanged package entry is verified against the source before
publication. Exact original files are backed up under
`<month>/_cleanup_archive/<timestamp>`; server copies are hash-checked. Local
staging uses `temp/output_cleanup` on the repo drive. Allow space for staging,
outputs and retained backups. A failed publication attempts rollback. If a machine
or network interruption prevents recovery, retain the backups, lock marker and
`transaction.json`; resolve that transaction before retrying. Do not delete these
as a shortcut to rerunning cleanup.

Preview with the same full verification but no server changes:

```powershell
python cleanup_existing_output.py --check
```

An explicit monthly path is optional (also supports folders containing only CLOSE):

```powershell
python cleanup_existing_output.py "\\192.168.9.72\2026\9. SEPTEMBER 2026"
```

Cleanup is separate from the normal pipeline and does not repair files inside old
archive folders. Repeating a successful cleanup does not move the same rows again.

- Add structured logging and run metadata (duration, row counts per step).
- Add smoke tests for `process_status.py`, `process_status_rt.py`, and `process_template.py`.
