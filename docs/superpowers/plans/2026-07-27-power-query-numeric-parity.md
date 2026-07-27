# Power Query Numeric Type Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Convert every numeric Power Query template column to a real numeric value before Excel or CSV output.

**Architecture:** Add one strict conversion boundary to `TemplateProcessor` after final schema/date processing and before output writing. The converter separates nullable integer columns from decimal-capable columns, normalizes spreadsheet text guards, and rejects malformed values.

**Tech Stack:** Python 3.13, pandas nullable dtypes, pytest, openpyxl.

## Global Constraints

- Integer contract: `QTY`, `GOODS_VALUE`, `INSURANCE_VALUE(+)`, `AMOUNT`, `AGING`, `ETD`, `SLA`, `BILNOTE_AMOUNT`, `AGING_ONGOING`, `CORRECT_AMOUNT`, `CLOSING_OTS`.
- Decimal contract: `WEIGHT`, `STATUS_LATITUDE`, `STATUS_LONGITUDE`.
- Blank/null remains missing.
- Leading apostrophes and surrounding whitespace are removed only for contracted numeric columns.
- Nonnumeric values and fractional values in integer columns raise descriptive errors.
- No locale or thousands-separator guessing.
- Conversion occurs after final schema/date processing and before all output writing.

---

### Task 1: Strict numeric converter

**Files:**
- Modify: `process_template.py`
- Test: `tests/test_process_template.py`

**Interfaces:**
- Consumes: `convert_power_query_numeric_columns(df: pd.DataFrame)`.
- Produces: a copied DataFrame with integer-contract columns using pandas `Int64` and decimal-contract columns using pandas `Float64`.

- [ ] **Step 1: Write failing successful-conversion test**

```python
def test_convert_power_query_numeric_columns_parses_excel_text_guards():
    source = pd.DataFrame({
        "QTY": ["'1.0", " 2 ", "", pd.NA],
        "GOODS_VALUE": ["'227900.0", "100", None, None],
        "CLOSING_OTS": ["6.0", 3, None, None],
        "WEIGHT": ["'0.5", "1.0", "", pd.NA],
        "STATUS_LATITUDE": ["-6.2", None, None, None],
        "STATUS_LONGITUDE": ["106.8", None, None, None],
    })

    result = processor().convert_power_query_numeric_columns(source)

    assert result["QTY"].tolist()[:2] == [1, 2]
    assert result["GOODS_VALUE"].tolist()[:2] == [227900, 100]
    assert result["CLOSING_OTS"].tolist()[:2] == [6, 3]
    assert result["WEIGHT"].tolist()[:2] == [0.5, 1.0]
    assert str(result["QTY"].dtype) == "Int64"
    assert str(result["WEIGHT"].dtype) == "Float64"
    assert result["QTY"].iloc[2:].isna().all()
```

Also add this Excel integration test before production code exists; both tests
initially fail because the converter method is absent:

```python
def test_excel_writer_writes_converted_numeric_values_as_numeric_cells(tmp_path):
    subject = processor()
    typed = subject.convert_power_query_numeric_columns(pd.DataFrame({
        "QTY": ["'1.0"],
        "WEIGHT": ["0.5"],
    }))
    path = tmp_path / "numeric.xlsx"

    subject._save_dataframe(typed, str(path))

    workbook = load_workbook(path, read_only=True, data_only=True)
    row = list(workbook.active.iter_rows(min_row=2, max_row=2))[0]
    assert row[0].data_type == "n"
    assert row[0].value == 1
    assert row[1].data_type == "n"
    assert row[1].value == 0.5
    workbook.close()
```

- [ ] **Step 2: Run test and verify RED**

```powershell
python -m pytest tests/test_process_template.py::test_convert_power_query_numeric_columns_parses_excel_text_guards -q
```

Expected: FAIL because the method does not exist.

- [ ] **Step 3: Implement successful conversion**

Add class tuples `POWER_QUERY_INTEGER_COLUMNS` and
`POWER_QUERY_NUMBER_COLUMNS`. Implement a helper that maps each present column
through string trimming, leading-apostrophe removal, blank-to-NA replacement,
and `pd.to_numeric(errors="coerce")`. Store source values and invalid masks for
Task 2. Convert integer columns to `Int64` only after confirming their numeric
values are integral; convert decimal columns to `Float64`.

- [ ] **Step 4: Run test and verify GREEN**

Run the Step 2 command. Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: convert Power Query numeric columns"
```

### Task 2: Strict invalid-value validation

**Files:**
- Modify: `process_template.py`
- Test: `tests/test_process_template.py`

**Interfaces:**
- Consumes: the converter from Task 1.
- Produces: `ValueError` containing the numeric column and up to five invalid original values.

- [ ] **Step 1: Write failing malformed and fractional tests**

```python
def test_convert_power_query_numeric_columns_rejects_nonnumeric_value():
    with pytest.raises(ValueError, match=r"QTY.*not-a-number"):
        processor().convert_power_query_numeric_columns(
            pd.DataFrame({"QTY": ["not-a-number"]})
        )


def test_convert_power_query_numeric_columns_rejects_fractional_integer():
    with pytest.raises(ValueError, match=r"QTY.*1.5"):
        processor().convert_power_query_numeric_columns(
            pd.DataFrame({"QTY": ["1.5"]})
        )
```

- [ ] **Step 2: Run tests and verify RED**

```powershell
python -m pytest tests/test_process_template.py::test_convert_power_query_numeric_columns_rejects_nonnumeric_value tests/test_process_template.py::test_convert_power_query_numeric_columns_rejects_fractional_integer -q
```

Expected: FAIL because coercion currently produces null or nullable integer
casting raises a generic error.

- [ ] **Step 3: Implement descriptive validation**

For each column, define nonblank source values independently from parsed
values. If nonblank input parsed to null, raise:

```text
Power Query numeric column QTY has invalid values: not-a-number
```

For integer columns, compare parsed values with their truncation and raise the
same message shape for fractional sources.

- [ ] **Step 4: Run all converter tests and verify GREEN**

```powershell
python -m pytest tests/test_process_template.py -q
```

Expected: all template tests pass.

- [ ] **Step 5: Commit**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: validate Power Query numeric values"
```

### Task 3: Pipeline integration

**Files:**
- Modify: `process_template.py`
- Test: `tests/test_process_template.py`

**Interfaces:**
- Consumes: fully reordered/date-converted template DataFrame.
- Produces: numeric-typed DataFrame passed to `_save_output`.

- [ ] **Step 1: Write failing process-order test**

Add a focused processor subclass or monkeypatch only external reference/output
operations, while using the real numeric converter. Feed the process pipeline
`QTY="'1.0"` and assert the DataFrame received by `_save_output` contains
numeric `1`, not text.

- [ ] **Step 2: Run process-order test and verify RED**

Expected: FAIL because `process()` does not yet invoke numeric conversion.

- [ ] **Step 3: Wire converter into `process()`**

After `_convert_date_columns(awb)` and before `_save_output(awb)`, add:

```python
awb = self.convert_power_query_numeric_columns(awb)
```

- [ ] **Step 4: Run template tests and verify GREEN**

```powershell
python -m pytest tests/test_process_template.py -q
```

Expected: all template tests pass.

- [ ] **Step 5: Commit**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: apply numeric contract before template output"
```

### Task 4: Full verification

**Files:**
- Verify only.

- [ ] **Step 1: Run syntax and diff checks**

```powershell
git diff --check
python -m compileall -q process_template.py
```

- [ ] **Step 2: Run full test suite**

```powershell
python -m pytest -q
```

- [ ] **Step 3: Inspect Git state**

```powershell
git status --short
git log -7 --oneline
```

Expected: all implementation changes committed; only the pre-existing
untracked `resume_step6.py` may remain.
