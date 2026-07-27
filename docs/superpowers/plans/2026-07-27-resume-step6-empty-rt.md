# Resume Step 6 Empty-RT Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `resume_step6.py` use empty RT fallback when the processed RT CSV does not exist.

**Architecture:** Extract processed-RT loading into a small pure filesystem boundary. `main()` consumes its DataFrame result without changing source recovery, archive handling, selection ordering, or template processing.

**Tech Stack:** Python 3.13, pandas, pathlib, pytest.

## Global Constraints

- Missing processed RT file returns a fresh empty DataFrame.
- Existing processed RT CSV is read with `dtype=str`.
- Existing malformed/unreadable CSV errors remain visible.
- `--start-from` behavior remains unchanged.
- `resume_step6.py` becomes a tracked repository file.

---

### Task 1: Processed RT loader and integration

**Files:**
- Modify/Track: `resume_step6.py`
- Create: `tests/test_resume_step6.py`

**Interfaces:**
- Consumes: `load_processed_rt(result_rt: Path)`.
- Produces: populated string-typed DataFrame for an existing CSV or a fresh empty DataFrame for a missing path.

- [ ] **Step 1: Write failing loader tests**

```python
import pandas as pd

from resume_step6 import load_processed_rt


def test_load_processed_rt_returns_fresh_empty_fallback_when_file_missing(
    tmp_path, capsys
):
    missing = tmp_path / "processed_status_rt_data.csv"

    first = load_processed_rt(missing)
    second = load_processed_rt(missing)
    first["mutated"] = [1]

    assert second.empty
    assert "Processed RT file not found" in capsys.readouterr().out


def test_load_processed_rt_reads_existing_csv_as_strings(tmp_path):
    path = tmp_path / "processed_status_rt_data.csv"
    path.write_text("AWB - Copy,QTY\nRT1,001\n", encoding="utf-8")

    result = load_processed_rt(path)

    assert result.loc[0, "AWB - Copy"] == "RT1"
    assert result.loc[0, "QTY"] == "001"
```

- [ ] **Step 2: Run tests and verify RED**

```powershell
python -m pytest tests/test_resume_step6.py -q
```

Expected: collection error because `load_processed_rt` does not exist.

- [ ] **Step 3: Implement loader**

Add before `main()`:

```python
def load_processed_rt(result_rt: Path) -> pd.DataFrame:
    if not result_rt.exists():
        print(
            "Processed RT file not found; using empty RT fallback",
            flush=True,
        )
        return pd.DataFrame()

    processed_rt = pd.read_csv(result_rt, dtype=str)
    print(f"Processed RT rows: {len(processed_rt):,}", flush=True)
    return processed_rt
```

Replace the unconditional `pd.read_csv()` and row-count print in `main()` with:

```python
processed_rt = load_processed_rt(result_rt)
```

- [ ] **Step 4: Run focused and full tests**

```powershell
python -m pytest tests/test_resume_step6.py -q
python -m pytest -q
```

Expected: all tests pass.

- [ ] **Step 5: Commit**

```powershell
git add -- resume_step6.py tests/test_resume_step6.py
git commit -m "fix: resume Step 6 without RT result"
```

### Task 2: Full verification

**Files:**
- Verify only.

- [ ] **Step 1: Run diff and compile checks**

```powershell
git diff --check
python -m compileall -q resume_step6.py
```

- [ ] **Step 2: Run complete suite**

```powershell
python -m pytest -q
```

- [ ] **Step 3: Inspect Git state**

```powershell
git status --short
git log -6 --oneline
```

Expected: no untracked `resume_step6.py` remains and all implementation files
are committed.
