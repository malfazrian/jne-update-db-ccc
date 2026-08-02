# Power Query Integer Rounding Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Match Power Query `Int64.Type` conversion by rounding fractional integer-column values with half-to-even semantics in both Python repositories.

**Architecture:** The source repository owns the tested numeric conversion contract. After a red-green TDD cycle there, apply the identical minimal conversion change to the standalone Load IT copy and exercise that copy directly with a focused Python check.

**Tech Stack:** Python 3, pandas nullable dtypes, pytest, PowerShell

## Global Constraints

- Round only `QTY`, `GOODS_VALUE`, `INSURANCE_VALUE(+)`, `AMOUNT`, `AGING`, `ETD`, `SLA`, `BILNOTE_AMOUNT`, `AGING_ONGOING`, `CORRECT_AMOUNT`, and `CLOSING_OTS`.
- Preserve `WEIGHT`, `STATUS_LATITUDE`, and `STATUS_LONGITUDE` as unrounded nullable `Float64` values.
- Use Power Query's default half-to-even behavior.
- Preserve missing values and continue rejecting populated nonnumeric values.
- Apply the behavior identically to `Bot Update DB DS` and `Bot Load IT`.
- Do not address DataFrame fragmentation or date-parser warnings in this change.

---

### Task 1: Define and Implement the Source Numeric Contract

**Files:**
- Modify: `tests/test_process_template.py:269`
- Modify: `process_template.py:45-87`

**Interfaces:**
- Consumes: `TemplateProcessor.convert_power_query_numeric_columns(df: pandas.DataFrame) -> pandas.DataFrame`
- Produces: nullable `Int64` integer-contract columns rounded half-to-even and nullable `Float64` number-contract columns left unrounded

- [ ] **Step 1: Replace the fractional-rejection test with a rounding regression test**

Replace `test_convert_power_query_numeric_columns_rejects_fractional_integer`
with:

```python
def test_convert_power_query_integer_columns_round_half_to_even():
    source = pd.DataFrame({
        "BILNOTE_AMOUNT": ["145795.7", "2.5", "3.5", "-1.5", pd.NA],
        "WEIGHT": ["1.75", "2.5", "3.5", "-1.5", pd.NA],
    })

    result = processor().convert_power_query_numeric_columns(source)

    assert result["BILNOTE_AMOUNT"].tolist()[:4] == [145796, 2, 4, -2]
    assert result["BILNOTE_AMOUNT"].isna().iloc[4]
    assert result["WEIGHT"].tolist()[:4] == [1.75, 2.5, 3.5, -1.5]
    assert str(result["BILNOTE_AMOUNT"].dtype) == "Int64"
    assert str(result["WEIGHT"].dtype) == "Float64"
```

- [ ] **Step 2: Run the new test and verify RED**

Run:

```powershell
python -m pytest tests/test_process_template.py::test_convert_power_query_integer_columns_round_half_to_even -q
```

Expected: FAIL with the current `ValueError` identifying fractional
`BILNOTE_AMOUNT` values.

- [ ] **Step 3: Implement the minimal half-to-even conversion**

Remove the fractional invalid-mask branch:

```python
if column in self.POWER_QUERY_INTEGER_COLUMNS:
    invalid_mask |= numeric.notna() & numeric.mod(1).ne(0)
```

and change the integer assignment to:

```python
if column in self.POWER_QUERY_INTEGER_COLUMNS:
    result[column] = numeric.round().astype("Int64")
else:
    result[column] = numeric.astype("Float64")
```

- [ ] **Step 4: Run numeric and template tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_process_template.py -q
```

Expected: all template tests PASS, including nonnumeric rejection and the new
rounding behavior.

- [ ] **Step 5: Run the source repository's full regression suite**

Run:

```powershell
python -m pytest -q
```

Expected: all tests PASS.

### Task 2: Synchronize and Verify the Load IT Copy

**Files:**
- Modify: `D:\RYAN\Python Scripts\Bot Load IT\process_template.py:45-87`

**Interfaces:**
- Consumes: the same `TemplateProcessor.convert_power_query_numeric_columns(df)` contract from Task 1
- Produces: Load IT conversion results identical to the source repository for fractional integer values

- [ ] **Step 1: Apply the identical minimal conversion change**

Remove the fractional invalid-mask branch and use:

```python
if column in self.POWER_QUERY_INTEGER_COLUMNS:
    result[column] = numeric.round().astype("Int64")
else:
    result[column] = numeric.astype("Float64")
```

- [ ] **Step 2: Exercise the actual Load IT module directly**

Run from the Load IT directory:

```powershell
@'
import pandas as pd
from process_template import TemplateProcessor

subject = TemplateProcessor(pd.DataFrame(), None, "unused.xlsx")
result = subject.convert_power_query_numeric_columns(pd.DataFrame({
    "BILNOTE_AMOUNT": ["145795.7", "174582.94", "2.5", "3.5"],
    "WEIGHT": ["1.75", "2.25", "2.5", "3.5"],
}))
assert result["BILNOTE_AMOUNT"].tolist() == [145796, 174583, 2, 4]
assert result["WEIGHT"].tolist() == [1.75, 2.25, 2.5, 3.5]
print(result.dtypes.to_dict())
'@ | python -
```

Expected: exit code 0 and dtypes containing `Int64Dtype()` for
`BILNOTE_AMOUNT` and `Float64Dtype()` for `WEIGHT`.

- [ ] **Step 3: Compare the conversion blocks across repositories**

Run:

```powershell
git diff --check
git diff -- process_template.py tests/test_process_template.py
```

Inspect `D:\RYAN\Python Scripts\Bot Load IT\process_template.py` alongside the
source conversion block and confirm the two implementations are identical.

- [ ] **Step 4: Commit the tracked source changes**

```powershell
git add -- process_template.py tests/test_process_template.py
git commit -m "fix: match Power Query integer rounding"
```

`Bot Load IT` is not a Git repository, so its synchronized file remains an
in-place filesystem change and is reported explicitly in the handoff.
