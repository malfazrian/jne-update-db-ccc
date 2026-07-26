# Null-Safe RT Merge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prevent invalid RT source files and null join keys from producing catastrophic pandas many-to-many merges.

**Architecture:** Validate RT CSV schema at ingestion, then isolate valid non-empty keys before template merge. Estimate valid-key join size before allocation and preserve left order/duplicate expansion.

**Tech Stack:** Python, pandas, NumPy, pytest.

## Global Constraints

- Preserve exact valid-key matching and duplicate expansion.
- Do not deduplicate valid RT records.
- Do not change date parsing or RT business rules.
- Work directly on `master` as previously authorized.

---

### Task 1: Reject Invalid RT CSV Schemas

**Files:** Modify `process_status_rt.py`; modify `tests/test_process_status_rt.py`.

**Interfaces:** `RTStatusProcessor.load_rt_files() -> DataFrame` skips files lacking `AWB`.

- [ ] Add a failing test creating one valid RT CSV and one request-list CSV, then assert only the valid row is returned and the skip diagnostic names the invalid file.
- [ ] Run the targeted test and confirm it fails because both CSVs are concatenated.
- [ ] After header cleanup, compute missing `{"AWB"}`; print a skip message and continue when missing.
- [ ] Run focused tests and commit scoped files as `fix: skip invalid RT source schemas`.

### Task 2: Null-Safe Guarded Template Merge

**Files:** Modify `process_template.py`; modify `tests/test_process_template.py`.

**Interfaces:** `TemplateProcessor.merge_rt(...) -> DataFrame` excludes null/empty keys from matching and raises `ValueError` before oversized valid-key joins.

- [ ] Add failing tests where two null left keys and three null right keys remain two output rows, valid duplicate keys expand normally in stable left order, and repeated valid keys exceed a configurable/helper guard.
- [ ] Run targeted tests and confirm null keys currently create six rows.
- [ ] Add a private projected-match helper using value counts; raise above `max(10_000_000, 20 * left_rows)` with top contributors.
- [ ] Add stable row IDs, split valid/invalid left keys, filter right keys, merge valid rows, append invalid rows with null RT columns, stable-sort, and remove helpers.
- [ ] Run focused tests and commit scoped files as `fix: guard RT template joins`.

### Task 3: Full Verification

**Files:** Verify all modified production and test files.

- [ ] Run `python -m pytest -v` and require zero failures.
- [ ] Run `python -m compileall -q process_status_rt.py process_template.py tests` and `git diff --check`.
- [ ] Inspect `git status --short` and recent commits; confirm a clean working tree and no unrelated changes.
