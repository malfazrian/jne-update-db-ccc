# Resume Step 6 Empty-RT Design

## Goal

Allow `resume_step6.py` to resume template generation when the preceding run
found no RT numbers and therefore did not create
`data/result_query/processed_status_rt_data.csv`.

## Current Failure

The runner unconditionally calls `pd.read_csv()` on the processed RT path.
When Steps 2–5 were intentionally skipped, the file does not exist and resume
fails before reading any processed-status artifact.

## Loader Boundary

Add:

```python
load_processed_rt(result_rt: Path) -> pd.DataFrame
```

Behavior:

- if `result_rt` exists, read it with `dtype=str` and report the row count;
- if it does not exist, print
  `Processed RT file not found; using empty RT fallback` and return a fresh
  empty DataFrame;
- CSV parsing errors for an existing file remain errors and are not converted
  into empty fallback.

`main()` will use this helper instead of calling `pd.read_csv()` directly.

## Resume Flow

All other resume behavior remains unchanged:

- processed-status files are read from `data/status`;
- `--start-from` selects that file and all later files in sorted order;
- missing recorded sources are recovered from `data/archive`;
- an original source that still exists is archived before template output;
- `TemplateProcessor` receives either populated RT data or the empty fallback;
- the existing no-RT template behavior supplies non-RT statuses and blank RT
  fields.

## Repository Status

`resume_step6.py`, previously an untracked operational utility, becomes a
tracked repository file. No temporary logs or generated output files are
committed.

## Error Handling

- Missing processed RT file is an expected fallback.
- Existing but unreadable/malformed processed RT CSV raises the pandas error.
- Missing processed-status selection still raises the existing clear error.
- Missing source in both its recorded path and archive still raises
  `FileNotFoundError`.

## Testing

Automated tests will verify:

- missing RT path returns a fresh empty DataFrame and emits the fallback
  diagnostic;
- an existing RT CSV is read as strings and preserves values such as leading
  zeros;
- two missing-path calls do not share mutable DataFrame state;
- existing full regression tests remain passing.

## Out of Scope

- Adding an `--only` option.
- Changing `--start-from` ordering.
- Running Step 5 from the resume utility.
- Reusing a stale processed RT file from another location.
