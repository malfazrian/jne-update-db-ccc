# Process Status RT Power Query Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `process_status_rt.py` reproduce the intended recorded Power Query transformations while retaining multi-CSV loading and masked contact fields.

**Architecture:** Retain the staged `RTStatusProcessor` pipeline and correct parity inside the existing transformation methods. Add focused in-memory pandas regression tests that isolate null semantics, lookup behavior, date precedence, Banmas labels, and final schema.

**Tech Stack:** Python, pandas, NumPy, pytest.

## Global Constraints

- Keep processing every CSV in the configured folder.
- Keep `CONTACT` and `NOTELP` masked as `*****`.
- Treat the recorded early `ORG_DEST` reference as intended logic and calculate it before `OM_HVO`.
- Continue loading the position lookup from the existing Python reference input and `posisisis` sheet.
- Do not modify unrelated modules or the recorded M files.

---

### Task 1: Null and Lookup Semantics

**Files:**
- Modify: `process_status_rt.py:61-219`
- Create: `tests/test_process_status_rt.py`

**Interfaces:**
- Consumes: `RTStatusProcessor.initial_transforms`, `add_status_columns`, and `add_block2_columns` DataFrame APIs.
- Produces: the same public methods with Power Query-compatible cell values.

- [ ] **Step 1: Write failing regression tests**

Create tests that instantiate `RTStatusProcessor("", "", "", "")` and assert:

```python
def test_initial_transform_masks_contacts_and_missing_awb_delimiter():
    source = pd.DataFrame({"AWB": ["prefix'123", "123"], "CONTACT": ["a", "b"], "NOTELP": ["1", "2"]})
    result = processor.initial_transforms(source)
    assert result["AWB - Copy"].iloc[0] == "123"
    assert pd.isna(result["AWB - Copy"].iloc[1])
    assert result["CONTACT"].tolist() == ["*****", "*****"]
    assert result["NOTELP"].tolist() == ["*****", "*****"]

def test_missing_hvi_and_destination_are_not_classified_as_hvi():
    result = processor.add_status_columns(status_source(HVI_NO=np.nan, DEST=np.nan))
    assert result.loc[0, "Status Inbound"] == "Un Inbound"

def test_missing_pod_lookup_follows_power_query_revision_fallback():
    result = processor.add_block2_columns(block2_source(), status_pod_source())
    assert result.loc[0, "Status_Update"] == "Auto Closed Origin (CL1)"

def test_irregularity_lookup_is_exact_without_whitespace_normalization():
    source = block2_source(IREG_CODE=" X01 ")
    lookup = status_pod_source(POD_CODE="X01", status="Damage")
    result = processor.add_block2_columns(source, lookup)
    assert pd.isna(result.loc[0, "Status Irregularity"])
```

Include minimal DataFrame factory helpers containing every column accessed by each tested method.

- [ ] **Step 2: Verify RED**

Run: `python -m pytest tests/test_process_status_rt.py -v`

Expected: failures for delimiter-free AWB, null HVI comparison, missing lookup revision fallback, and whitespace-normalized irregularity lookup.

- [ ] **Step 3: Implement minimal parity corrections**

In `initial_transforms`, split only strings containing `'` and assign `np.nan` otherwise. In inbound logic, require non-null `HVI_NO` and `DEST` before comparing prefixes. Remove `IREG_CODE`/`POD_CODE` trimming. Express revision conditions with explicit `pd.isna`/`pd.notna` branches so missing lookup values follow the recorded M chain rather than Python's `NaN != value` behavior.

- [ ] **Step 4: Verify GREEN**

Run: `python -m pytest tests/test_process_status_rt.py -v`

Expected: all Task 1 tests pass.

- [ ] **Step 5: Commit Task 1**

```powershell
git add -- process_status_rt.py tests/test_process_status_rt.py
git commit -m "fix: align RT status null and lookup semantics"
```

### Task 2: Banmas and Date Precedence

**Files:**
- Modify: `process_status_rt.py:222-437`
- Modify: `tests/test_process_status_rt.py`

**Interfaces:**
- Consumes: `RTStatusProcessor.add_block3_columns` and `add_block4_columns`.
- Produces: final Banmas labels and Power Query-equivalent milestone dates.

- [ ] **Step 1: Write failing regression tests**

Add tests asserting:

```python
def test_on_forward_banmas_label_uses_hvo_area():
    result = processor.add_block3_columns(block3_source(), posisi_source(), hub_source())
    assert result.loc[0, "DEST_REV"] == "CCC"
    assert result.loc[0, "Cek Inbound Banmas"] == "On Forward from Return Bandara Mas"

def test_om_hvo_hbg_uses_first_hvo_for_same_origin_destination():
    source = block4_source(
        ORIGIN="CGK", DEST="CGK", OUTBOUND_MANIFEST_DATE=pd.NaT,
        **{"1ST_HVO_DATE": pd.Timestamp("2026-07-20"), "HBG_DATE": pd.NaT},
    )
    result = processor.add_block4_columns(source)
    assert result.loc[0, "OM/HVO/HBG Date RT"] == pd.Timestamp("2026-07-20")

def test_hbg_date_takes_precedence_over_om_hvo():
    source = block4_source(
        ORIGIN="CGK", DEST="CGK", OUTBOUND_MANIFEST_DATE=pd.Timestamp("2026-07-19"),
        **{"1ST_HVO_DATE": pd.Timestamp("2026-07-20"), "HBG_DATE": pd.Timestamp("2026-07-21")},
    )
    result = processor.add_block4_columns(source)
    assert result.loc[0, "OM/HVO/HBG Date RT"] == pd.Timestamp("2026-07-21")
```

- [ ] **Step 2: Verify RED**

Run: `python -m pytest tests/test_process_status_rt.py -v`

Expected: missing on-forward label and missing `1ST_HVO_DATE` fallback failures.

- [ ] **Step 3: Implement minimal parity corrections**

Retain the HVI/HVO lookup columns until the final Banmas label is calculated. When `DEST_REV == "CCC"` and the initial inbound-Banmas marker is null, produce `"On Forward from " + AREA_HVO`, matching Power Query text combination. In block 4 calculate a null-safe origin/destination prefix equality, then calculate `OM_HVO` as `1ST_HVO_DATE` only when outbound is null and prefixes match; finally prefer `HBG_DATE` over `OM_HVO`.

- [ ] **Step 4: Verify GREEN**

Run: `python -m pytest tests/test_process_status_rt.py -v`

Expected: all Task 1 and Task 2 tests pass.

- [ ] **Step 5: Commit Task 2**

```powershell
git add -- process_status_rt.py tests/test_process_status_rt.py
git commit -m "fix: align RT Banmas and journey dates"
```

### Task 3: Final Output Ordering and Full Verification

**Files:**
- Modify: `process_status_rt.py:439-463`
- Modify: `tests/test_process_status_rt.py`

**Interfaces:**
- Consumes: `RTStatusProcessor.clean_columns`.
- Produces: Power Query `Table.ReorderColumns` behavior: named columns first, all other source columns retained afterward, and `Date R25`/`Date R24` last.

- [ ] **Step 1: Write a failing schema regression test**

Parse or define the expected Power Query output list in the test and assert exact equality:

```python
def test_clean_columns_reorders_without_dropping_unlisted_source_columns():
    source = pd.DataFrame(columns=expected_reordered_columns + ["SINGLE_LEG", "PROJECT_KR"])
    result = processor.clean_columns(source)
    assert result.columns[:len(expected_reordered_columns)].tolist() == expected_reordered_columns
    assert "SINGLE_LEG" in result.columns
    assert "PROJECT_KR" in result.columns
    assert result.columns[-2:].tolist() == ["Date R25", "Date R24"]
```

The preferred list must follow the `Reordered Columns` step in `main.txt`. The test fixture also includes columns omitted from that list to prove they are retained, because `Table.ReorderColumns` does not select or remove columns.

- [ ] **Step 2: Verify RED**

Run: `python -m pytest tests/test_process_status_rt.py::test_clean_columns_matches_power_query_final_schema -v`

Expected: failure showing that the current `reindex` selection does not reproduce Power Query ordering/retention.

- [ ] **Step 3: Implement reorder-with-retention**

Use the exact Power Query preferred order for columns that exist, append every unlisted DataFrame column in its current order, and force `Date R25`/`Date R24` to the final two positions. Do not synthesize absent columns: Power Query reorder would error for missing required columns, while the existing pipeline input contract supplies them.

- [ ] **Step 4: Run full verification**

```powershell
python -m pytest -v
python -m compileall -q process_status_rt.py tests
git diff --check
```

Expected: all tests pass, compile exits 0, and diff check emits no errors.

- [ ] **Step 5: Review scope and commit**

Run `git status --short` and `git diff -- process_status_rt.py tests/test_process_status_rt.py`; confirm unrelated existing edits are excluded.

```powershell
git add -- process_status_rt.py tests/test_process_status_rt.py
git commit -m "fix: match RT Power Query output schema"
```
