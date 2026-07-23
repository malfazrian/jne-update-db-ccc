# Process Status Power Query Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Align `process_status.py` with the recorded Power Query while preserving the approved input parser and contact masking exceptions.

**Architecture:** Keep the `StatusProcessor` public API and staged pipeline. Correct each stage in place and cover it with in-memory pandas tests plus temporary CSV tests for row retention.

**Tech Stack:** Python, pandas, NumPy, pytest.

## Global Constraints

- Keep file-or-directory loading, encoding fallback, pandas quote parsing, and header cleanup.
- Keep `CONTACT` and `NOTELP` masked as `*****`.
- Retain every input row, including duplicate and null AWBs.
- Do not modify unrelated processors or recorded Power Query files.

---

### Task 1: Input Rows and Exact Lookups

**Files:**
- Modify: `process_status.py:25-207`
- Create: `tests/test_process_status.py`

**Interfaces:**
- Consumes: `StatusProcessor.load_data(path: str)` and `merge_status_pod(df: DataFrame)`.
- Produces: the same APIs with row-retaining input and exact expanding joins.

- [ ] **Step 1: Write failing tests**

Add tests using `tmp_path` and in-memory frames:

```python
def test_load_data_retains_duplicate_and_blank_awbs(tmp_path):
    csv_path = tmp_path / "status.csv"
    csv_path.write_text("AWB,VALUE\nA,1\nA,2\n,3\n,4\n", encoding="utf-8")
    result = processor.load_data(str(csv_path))
    assert len(result) == 4
    assert result["AWB"].isna().sum() == 2

def test_merge_status_pod_uses_exact_keys_and_expands_duplicate_matches():
    source = pd.DataFrame({"NEWCODING": [" X "], "IREG_CODE": [None]})
    processor.status_pod_df = pd.DataFrame({
        "POD_CODE": ["X", " X ", " X "],
        "Status POD Update": ["wrong", "first", "second"],
    })
    result = processor.merge_status_pod(source)
    assert result["Status POD Update"].tolist() == ["first", "second"]
```

- [ ] **Step 2: Verify RED**

Run: `python -m pytest tests/test_process_status.py -v`

Expected: duplicate AWBs are removed/nulls become `"nan"`, and trimmed/deduplicated lookup results differ.

- [ ] **Step 3: Implement minimal input and lookup corrections**

Read AWB with pandas nullable string dtype and remove `drop_duplicates`. Merge directly against `self.status_pod_df[["POD_CODE", "Status POD Update"]]` twice without trimming, null replacement, or `drop_duplicates`.

- [ ] **Step 4: Verify GREEN and commit**

Run `python -m pytest tests/test_process_status.py -v`, then commit only `process_status.py` and `tests/test_process_status.py` with message `fix: retain status rows and exact lookups`.

### Task 2: Revision Chain and Source-Column Preservation

**Files:**
- Modify: `process_status.py:209-334`
- Modify: `tests/test_process_status.py`

**Interfaces:**
- Consumes: `StatusProcessor.apply_revisions(df: DataFrame)`.
- Produces: `Status_Update` matching Status Origin, Undel, irregularity, and final OFD M steps without mutating source columns.

- [ ] **Step 1: Write failing revision tests**

Use a fixture containing every column accessed by `apply_revisions` and add:

```python
def test_status_origin_requires_null_awb_cancel():
    result = processor.apply_revisions(revision_source(
        status_pod=None, awb_cancel="N", newcoding="ABC", cek_manifest="Un Manifest"
    ))
    assert pd.isna(result.loc[0, "Status_Update"])

def test_cl1_status_can_be_revised_to_problem_xray():
    result = processor.apply_revisions(revision_source(
        status_pod="Auto Closed Origin (CL1)", newcoding="ABC",
        irregularity="Tidak Lolos X-Ray", cek_manifest="Un Manifest"
    ))
    assert result.loc[0, "Status_Update"] == "Problem X-Ray"

@pytest.mark.parametrize("transit_date, expected", [
    (pd.Timestamp("2026-07-22"), "On Forward Destination (Origin)"),
    (pd.NaT, "On Forward Destination (Uninbound)"),
])
def test_final_on_forward_revision(transit_date, expected):
    result = processor.apply_revisions(revision_source(
        status_pod="On Forward Destination", inbound=None, transit_date=transit_date
    ))
    assert result.loc[0, "Status_Update"] == expected

def test_revision_comparisons_do_not_mutate_source_columns():
    source = revision_source(date_runsheet=pd.Timestamp("2026-07-23 12:34"), confirm=None)
    result = processor.apply_revisions(source)
    assert result.loc[0, "DATE_RUNSHEET"] == pd.Timestamp("2026-07-23 12:34")
    assert pd.isna(result.loc[0, "CONFIRM_SHIPMENT_UNDEL"])
```

- [ ] **Step 2: Verify RED**

Run the four targeted tests. Expected: incorrect Status Origin guards, missing OFD suffixes, and mutated datetime/confirmation columns.

- [ ] **Step 3: Implement exact revision sequencing**

Create local `date_runsheet` and `report_date` Series for comparisons. Define `origin_revisable = status.isna() | status.eq("Auto Closed Origin (CL1)")` and `cancel_is_null = df["AWB_CANCEL"].isna()` for every matching M branch. Use `df["CONFIRM_SHIPMENT_UNDEL"].astype("string").str.contains("WH", na=False)` only as a mask. After irregularity, apply the two OFD results using `INBOUND_MANIFEST` and `TRANSIT_MANIFEST_DATE`.

- [ ] **Step 4: Verify GREEN and commit**

Run `python -m pytest tests/test_process_status.py -v`, then commit the two scoped files with message `fix: align status revision chain`.

### Task 3: Power Query Reorder Semantics and Verification

**Files:**
- Modify: `process_status.py:336-385`
- Modify: `tests/test_process_status.py`

**Interfaces:**
- Consumes: `StatusProcessor.clean_columns(df: DataFrame)`.
- Produces: preferred Power Query order with unlisted columns retained.

- [ ] **Step 1: Write a failing output test**

```python
def test_clean_columns_reorders_without_dropping_unlisted_columns():
    source = pd.DataFrame(columns=["EXTRA", "AWB", "Status_Update"])
    result = processor.clean_columns(source)
    assert result.columns.tolist() == ["AWB", "Status_Update", "EXTRA"]
```

Also assert every explicit M helper column is removed when present.

- [ ] **Step 2: Verify RED**

Run the targeted test. Expected: `EXTRA` is absent.

- [ ] **Step 3: Implement reorder-with-retention**

Drop the explicit M helper columns with `errors="ignore"`; build `preferred` from available ordered names, then append every DataFrame column not in `preferred`.

- [ ] **Step 4: Run complete verification**

```powershell
python -m pytest -v
python -m compileall -q process_status.py tests
git diff --check
git status --short
```

Expected: all tests pass, compile and diff checks exit zero, and unrelated local edits remain unstaged.

- [ ] **Step 5: Commit scoped files**

Commit `process_status.py` and `tests/test_process_status.py` with message `fix: preserve status output columns`.
