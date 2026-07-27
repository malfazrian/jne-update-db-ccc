# Power Query Template Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make template output use the exact 217-column Power Query schema, date-only `DATE` values, and reliable exact-key RT enrichment with zero-coverage protection.

**Architecture:** `RTStatusProcessor` owns canonical construction of `AWB - Copy`; `TemplateProcessor` validates exact-key coverage and retains its null-safe guarded merge. Final date semantics and schema enforcement remain inside `TemplateProcessor`, immediately before output writing.

**Tech Stack:** Python 3.13, pandas, NumPy, pytest, openpyxl.

## Global Constraints

- Output contains exactly the recorded 217 Power Query columns in the recorded order.
- `DATE` is the date component of `TGL_ENTRY`, represented as a normalized pandas/Excel datetime.
- Template RT matching remains an exact join from `CONNOTE_RETURN_RT` to canonical `AWB - Copy`.
- Null and empty keys never match.
- Partial RT coverage is allowed; zero coverage with non-empty left RT keys fails before output.
- Existing projected join-size guard and duplicate expansion remain intact.
- Do not change OPEN/CLOSE population logic, contact masking, or the aging/career enhancement.

---

### Task 1: Canonical RT lookup key

**Files:**
- Modify: `process_status_rt.py:70-79`
- Test: `tests/test_process_status_rt.py`

**Interfaces:**
- Consumes: raw `df["AWB"]` as a nullable/string-like pandas Series.
- Produces: `df["AWB - Copy"]` as a pandas string Series containing the trimmed substring after the first apostrophe, or the trimmed plain AWB when no apostrophe exists.

- [ ] **Step 1: Write failing canonical-key tests**

Add a test using real `initial_transforms()` behavior:

```python
def test_initial_transform_builds_canonical_rt_key_from_delimited_and_plain_awb():
    source = pd.DataFrame({
        "AWB": ["prefix'RT1", "'RT2", " RT3 ", pd.NA, ""],
        "CONTACT": ["1"] * 5,
        "NOTELP": ["2"] * 5,
    })

    result = processor().initial_transforms(source)

    assert result["AWB - Copy"].tolist() == [
        "RT1", "RT2", "RT3", pd.NA, pd.NA
    ]
```

Use `pd.isna` assertions for nullable elements if direct list equality is
ambiguous.

- [ ] **Step 2: Run the test and verify RED**

Run:

```powershell
python -m pytest tests/test_process_status_rt.py::test_initial_transform_builds_canonical_rt_key_from_delimited_and_plain_awb -q
```

Expected: FAIL because plain `RT3` currently becomes null.

- [ ] **Step 3: Implement canonical extraction**

In `initial_transforms()`, convert AWB to pandas string, strip whitespace,
split once on the apostrophe, use the post-delimiter portion when present,
otherwise retain the stripped plain value, and replace empty keys with
`pd.NA`. Preserve contact masking unchanged.

- [ ] **Step 4: Run RT processor tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_process_status_rt.py -q
```

Expected: all tests pass.

- [ ] **Step 5: Commit**

```powershell
git add -- process_status_rt.py tests/test_process_status_rt.py
git commit -m "fix: canonicalize RT lookup keys"
```

### Task 2: Exact RT coverage validation

**Files:**
- Modify: `process_template.py:181-205`
- Test: `tests/test_process_template.py`

**Interfaces:**
- Consumes: string-cast `CONNOTE_RETURN_RT`, string-cast `AWB - Copy`, and the existing valid-key masks.
- Produces: diagnostic coverage output and a `ValueError` only when the left side has non-empty RT keys and exact matched-row count is zero.

- [ ] **Step 1: Write failing zero-coverage and partial-coverage tests**

Add:

```python
def test_merge_rt_rejects_zero_coverage_for_nonempty_rt_keys():
    rt = pd.DataFrame([{"AWB - Copy": "OTHER", "Status_RT2": "RT Final"}])

    with pytest.raises(
        ValueError,
        match=r"zero exact coverage.*RT1",
    ):
        processor().merge_rt(
            merge_awb("RT1"), rt, posisi_source(), last_status_zona()
        )


def test_merge_rt_allows_partial_exact_coverage(capsys):
    awb = pd.concat([merge_awb("RT1"), merge_awb("MISSING")], ignore_index=True)
    rt = pd.DataFrame([{"AWB - Copy": "RT1", "Status_RT2": "RT Final"}])

    result = processor().merge_rt(
        awb, rt, posisi_source(), last_status_zona()
    )

    assert result["Update Status by RT"].tolist() == ["RT Final", "Non RT"]
    output = capsys.readouterr().out
    assert "matched=1" in output
    assert "unmatched=1" in output
```

- [ ] **Step 2: Run the tests and verify RED**

Run:

```powershell
python -m pytest tests/test_process_template.py::test_merge_rt_rejects_zero_coverage_for_nonempty_rt_keys tests/test_process_template.py::test_merge_rt_allows_partial_exact_coverage -q
```

Expected: the zero-coverage test fails because the current merge silently
falls back, and the partial diagnostic assertion fails because no coverage
message exists.

- [ ] **Step 3: Implement coverage calculation and validation**

After valid-key filtering and before projected-size calculation:

- build the set/index of valid right keys;
- count valid left rows whose key is present;
- calculate unmatched valid left rows;
- print `RT exact coverage: keys=<n>, matched=<n>, unmatched=<n>`;
- include up to five distinct unmatched keys in diagnostics;
- if valid left row count is positive and matched count is zero, raise
  `ValueError` containing `zero exact coverage` and the unmatched sample.

Do not strip or otherwise mutate keys inside `TemplateProcessor`.

- [ ] **Step 4: Run template tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_process_template.py -q
```

Expected: all tests pass, including null safety, duplicate expansion, stable
order, and the projected-size guard.

- [ ] **Step 5: Commit**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: validate exact RT merge coverage"
```

### Task 3: Date-only semantics and exact 217-column contract

**Files:**
- Modify: `process_template.py:370-411`
- Modify: `process_template.py:560-585`
- Test: `tests/test_process_template.py`

**Interfaces:**
- Consumes: processed template DataFrame with all upstream transform columns.
- Produces: normalized `DATE` and a DataFrame containing exactly the literal Power Query column list.

- [ ] **Step 1: Write failing `DATE` normalization test**

Add:

```python
def test_add_final_columns_normalizes_date_to_midnight():
    source = pd.DataFrame({
        "GROUPING_OTS": ["Closed"],
        "BIG_GROUPING_CUST": ["OTHER"],
        "Update Status by RT": ["Success"],
        "CODING": ["P01"],
        "TGL_ENTRY": ["2026-06-02 15:31:00"],
    })

    result = processor().add_final_columns(source)

    assert result.loc[0, "DATE"] == pd.Timestamp("2026-06-02")
    assert result.loc[0, "PERIODE_OTS"] == "01-03"
    assert result.loc[0, "CLOSING_OTS"] == 26
```

- [ ] **Step 2: Run the date test and verify RED**

Run:

```powershell
python -m pytest tests/test_process_template.py::test_add_final_columns_normalizes_date_to_midnight -q
```

Expected: FAIL because `DATE` retains `15:31:00`.

- [ ] **Step 3: Normalize `DATE`**

After `try_parse_column`, assign `.dt.normalize()` to `awb["DATE"]` before
deriving the day.

- [ ] **Step 4: Run the date test and verify GREEN**

Run the command from Step 2. Expected: PASS.

- [ ] **Step 5: Write failing exact-schema test**

Replace/extend the existing reorder test with a fixture that contains all
recorded Power Query output names plus extras:

```python
def test_reorder_columns_enforces_exact_power_query_schema():
    wanted = processor().power_query_output_columns()
    source = pd.DataFrame([{column: pd.NA for column in wanted}])
    source["Update Status by RT"] = "Success"
    source["STATUS_POD_UPDATE"] = "temporary"
    source["LAST_OFFICE_DATE"] = "extra"
    source["SOURCE_FILE"] = "extra"

    result = processor().reorder_columns(source)

    assert result.columns.tolist() == wanted
    assert len(result.columns) == 217
    assert result.loc[0, "STATUS_POD_UPDATE"] == "Success"
```

Add a second test that removes `AWB` and expects a `ValueError` listing `AWB`.
The public/class helper `power_query_output_columns() -> list[str]` returns a
fresh list so callers cannot mutate the contract.

- [ ] **Step 6: Run schema tests and verify RED**

Run:

```powershell
python -m pytest tests/test_process_template.py -q
```

Expected: FAIL because the helper does not exist and current reordering appends
extra columns instead of enforcing the schema.

- [ ] **Step 7: Implement the exact schema contract**

Extract the existing tab-separated literal to:

```python
@staticmethod
def power_query_output_columns() -> list[str]:
    return [column.strip() for column in POWER_QUERY_OUTPUT_COLUMNS.split("\t")]
```

After cleanup/rename, validate every required name exists. Raise:

```python
ValueError(
    "Template output is missing required Power Query columns: "
    + ", ".join(missing)
)
```

Return only `awb.loc[:, wanted_columns]`; do not append remaining columns.

- [ ] **Step 8: Run all template tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_process_template.py -q
```

Expected: all tests pass.

- [ ] **Step 9: Commit**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: enforce Power Query template contract"
```

### Task 4: Full verification

**Files:**
- Verify only; no planned production changes.

**Interfaces:**
- Consumes: all changes from Tasks 1–3.
- Produces: fresh evidence that syntax and the complete regression suite pass.

- [ ] **Step 1: Run diff and syntax checks**

```powershell
git diff --check
python -m compileall -q process_status_rt.py process_template.py
```

Expected: exit code 0.

- [ ] **Step 2: Run complete test suite**

```powershell
python -m pytest -q
```

Expected: all tests pass with zero failures.

- [ ] **Step 3: Inspect repository state**

```powershell
git status --short
git log -5 --oneline
```

Expected: only the pre-existing untracked `resume_step6.py` may remain; no
uncommitted files from this implementation remain.
