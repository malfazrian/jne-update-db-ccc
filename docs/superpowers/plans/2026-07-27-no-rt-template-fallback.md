# No-RT Template Fallback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Step 6 complete with non-RT fallback when Step 1 finds zero RT numbers.

**Architecture:** Normalize absent RT input at both orchestration and template boundaries. Preserve the existing merge pipeline, but treat a right side with no valid RT lookup keys as intentional fallback while keeping the populated-but-zero-match coverage error.

**Tech Stack:** Python 3.13, pandas, pytest.

## Global Constraints

- Steps 2–5 remain skipped when total RT is zero.
- Every AWB remains exactly once during empty-RT fallback.
- RT-derived fields remain missing and status falls back to non-RT logic.
- Populated RT data with zero exact coverage still raises.
- Existing 217-column, date, numeric, duplicate, and join-size contracts remain unchanged.

---

### Task 1: Empty RT merge fallback

**Files:**
- Modify: `process_template.py`
- Test: `tests/test_process_template.py`

**Interfaces:**
- Consumes: `merge_rt()` with a nonempty AWB key and an RT DataFrame containing no valid `AWB - Copy`.
- Produces: one fallback output row with non-RT status and missing RT fields.

- [ ] **Step 1: Write failing fallback test**

```python
def test_merge_rt_uses_non_rt_fallback_when_rt_dataset_is_empty(capsys):
    empty_rt = pd.DataFrame(columns=["AWB - Copy", "Status_RT2"])

    result = processor().merge_rt(
        merge_awb("RT1"), empty_rt, posisi_source(), last_status_zona()
    )

    assert len(result) == 1
    assert result.loc[0, "Update Status by RT"] == "Non RT"
    assert pd.isna(result.loc[0, "ORIGIN RT"])
    assert pd.isna(result.loc[0, "CODING_RT"])
    assert "RT dataset has no valid keys" in capsys.readouterr().out
```

- [ ] **Step 2: Run test and verify RED**

```powershell
python -m pytest tests/test_process_template.py::test_merge_rt_uses_non_rt_fallback_when_rt_dataset_is_empty -q
```

Expected: FAIL with the existing zero exact coverage `ValueError`.

- [ ] **Step 3: Implement empty-right fallback**

After valid-key filtering, detect `rt_valid.empty`. Print:

```text
RT dataset has no valid keys; using non-RT fallback for <N> AWB rows
```

Skip only the zero-coverage exception in this condition. Continue through the
existing empty-right left merge so selected RT fields are missing and all
downstream calculations run.

- [ ] **Step 4: Run merge tests and verify GREEN**

```powershell
python -m pytest tests/test_process_template.py -q
```

Expected: all template tests pass, including populated zero-coverage failure.

- [ ] **Step 5: Commit**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: allow empty RT template fallback"
```

### Task 2: Defensive `None` RT boundary

**Files:**
- Modify: `process_template.py`
- Test: `tests/test_process_template.py`

**Interfaces:**
- Consumes: `TemplateProcessor(..., df_rt=None, ...)`.
- Produces: an empty internal RT DataFrame and a process pipeline that never calls `.copy()` on `None`.

- [ ] **Step 1: Write failing process-boundary test**

Adapt the existing focused process test:

```python
def test_process_treats_none_rt_input_as_empty_dataframe(monkeypatch):
    subject = TemplateProcessor(
        pd.DataFrame({"QTY": ["1"]}), None, "unused.xlsx"
    )
    # Patch reference-dependent transforms as identity, keeping process() real.
    # Capture the RT argument received by merge_rt.
    result = subject.process()
    assert captured_rt.empty
    assert result.loc[0, "QTY"] == 1
```

Use the same identity-boundary setup already present in
`test_process_applies_numeric_contract_before_output`; capture `merge_rt`'s
second argument rather than asserting on a mock call.

- [ ] **Step 2: Run test and verify RED**

```powershell
python -m pytest tests/test_process_template.py::test_process_treats_none_rt_input_as_empty_dataframe -q
```

Expected: FAIL at `self.df_rt.copy()`.

- [ ] **Step 3: Normalize `None` at construction**

In `TemplateProcessor.__init__`, set:

```python
self.df_rt = pd.DataFrame() if df_rt is None else df_rt
```

Do not normalize `df_awb`.

- [ ] **Step 4: Run template tests and verify GREEN**

```powershell
python -m pytest tests/test_process_template.py -q
```

- [ ] **Step 5: Commit**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: normalize absent RT input"
```

### Task 3: Orchestration empty DataFrame contract

**Files:**
- Modify: `update_db.py`
- Test: `tests/test_update_db.py`

**Interfaces:**
- Consumes: `new_processed_rt_frame()`.
- Produces: a fresh empty pandas DataFrame used to initialize
  `processed_rt_df`.

- [ ] **Step 1: Write failing contract test**

Create a small production helper boundary rather than exercising network and
APEX side effects:

```python
from update_db import new_processed_rt_frame


def test_new_processed_rt_frame_returns_fresh_empty_dataframe():
    first = new_processed_rt_frame()
    second = new_processed_rt_frame()
    first["x"] = [1]

    assert isinstance(second, pd.DataFrame)
    assert second.empty
```

- [ ] **Step 2: Run test and verify RED**

```powershell
python -m pytest tests/test_update_db.py::test_new_processed_rt_frame_returns_fresh_empty_dataframe -q
```

Expected: collection error because the helper does not exist.

- [ ] **Step 3: Implement and use orchestration helper**

Add:

```python
def new_processed_rt_frame():
    return pd.DataFrame()
```

Replace `processed_rt_df = None` in `main()` with
`processed_rt_df = new_processed_rt_frame()`. The helper returns a fresh object
per run and has no external side effects.

- [ ] **Step 4: Run orchestration and full tests**

```powershell
python -m pytest tests/test_update_db.py -q
python -m pytest -q
```

- [ ] **Step 5: Commit**

```powershell
git add -- update_db.py tests/test_update_db.py
git commit -m "fix: initialize empty RT result"
```

### Task 4: Full verification

**Files:**
- Verify only.

- [ ] **Step 1: Run diff and compile checks**

```powershell
git diff --check
python -m compileall -q update_db.py process_template.py
```

- [ ] **Step 2: Run complete suite**

```powershell
python -m pytest -q
```

- [ ] **Step 3: Inspect repository state**

```powershell
git status --short
git log -8 --oneline
```

Expected: implementation files are committed; only the pre-existing untracked
`resume_step6.py` may remain.
