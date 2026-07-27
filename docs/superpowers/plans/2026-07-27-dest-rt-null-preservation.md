# DEST RT Null Preservation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ensure an absent RT destination remains a genuine missing value instead of the literal string `"nan"`.

**Architecture:** Keep the change inside `TemplateProcessor.merge_rt`. Replace the NumPy conditional with pandas-native assignment followed by a null-safe mask for the existing `CCC` override.

**Tech Stack:** Python, pandas, pytest

## Global Constraints

- Change only the derivation of `DEST RT` in `TemplateProcessor.merge_rt`.
- Preserve `CCC` to `CGK10000` mapping.
- Preserve all other populated `DEST RT 2` values.
- Do not change RT matching, fallback behavior, output schema, or other fields.

---

### Task 1: Preserve Missing DEST RT Values

**Files:**
- Modify: `tests/test_process_template.py:138`
- Modify: `process_template.py:384`

**Interfaces:**
- Consumes: `TemplateProcessor.merge_rt(awb, rt, posisi_source, tabel_zona) -> pandas.DataFrame`
- Produces: `result["DEST RT"]` with pandas missing values preserved and `CCC` mapped to `CGK10000`

- [ ] **Step 1: Write the failing regression assertion**

Add this assertion to
`test_merge_rt_uses_non_rt_fallback_when_rt_dataset_is_empty`:

```python
assert pd.isna(result.loc[0, "DEST RT"])
```

This catches any implementation that turns an absent destination into a
non-null string such as `"nan"`.

- [ ] **Step 2: Run the focused test and verify RED**

Run:

```powershell
python -m pytest tests/test_process_template.py::test_merge_rt_uses_non_rt_fallback_when_rt_dataset_is_empty -q
```

Expected: FAIL because `result.loc[0, "DEST RT"]` is currently the string
`"nan"` and therefore `pd.isna(...)` returns `False`.

- [ ] **Step 3: Implement the minimal pandas-native assignment**

Replace the `np.where` block in `TemplateProcessor.merge_rt` with:

```python
awb["DEST RT"] = awb["DEST RT 2"].copy()
mask_dest_rt_ccc = awb["DEST RT 2"].eq("CCC").fillna(False)
awb.loc[mask_dest_rt_ccc, "DEST RT"] = "CGK10000"
```

This preserves the source column's missing-value representation and changes
only rows carrying the special `CCC` value.

- [ ] **Step 4: Run focused behavior tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_process_template.py::test_merge_rt_uses_non_rt_fallback_when_rt_dataset_is_empty tests/test_process_template.py::test_merge_rt_uses_status_rt2_and_maps_selected_fields -q
```

Expected: both tests PASS, proving both null preservation and the existing
`CCC` mapping.

- [ ] **Step 5: Run template and full regression suites**

Run:

```powershell
python -m pytest tests/test_process_template.py -q
python -m pytest -q
```

Expected: all tests PASS without failures.

- [ ] **Step 6: Commit the tested fix**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: preserve missing DEST RT values"
```
