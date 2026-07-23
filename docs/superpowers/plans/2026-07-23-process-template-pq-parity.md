# Process Template Power Query Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Align `process_template.py` with its recorded Power Query while retaining holiday-aware aging/career and output features.

**Architecture:** Keep `TemplateProcessor` and its public methods. Correct AWB/reference transforms, then RT/final-status flow, then cleanup/reorder and full pipeline order, with focused pandas regression tests at each boundary.

**Tech Stack:** Python, pandas, NumPy, pytest.

## Global Constraints

- Preserve `add_aging_carrer()` behavior.
- Preserve Excel/CSV writing and splitting behavior.
- Use exact joins and retain duplicate matches.
- Do not deduplicate final AWBs.
- Do not edit recorded M queries or unrelated processors.

---

### Task 1: AWB and Reference Parity

**Files:** Modify `process_template.py:38-138`; create `tests/test_process_template.py`.

**Interfaces:** `process_awb(...) -> DataFrame` remains unchanged.

- [ ] Write failing tests proving whitespace-sensitive undel/POD joins, duplicate lookup expansion, shipper industry rename, and Sunday-based `PERIODE_WEEK` around year boundaries.
- [ ] Run `python -m pytest tests/test_process_template.py -v`; expect failures from trimming, missing `CUST_INDUSTRY`, and ISO week numbering.
- [ ] Remove trim/null-to-empty key mutations; normalize join dtypes with nullable strings only; select/rename the seven shipper fields; calculate Sunday week as `strftime('%U').astype(int) + 1`.
- [ ] Re-run the focused tests and expect PASS.
- [ ] Commit `process_template.py` and `tests/test_process_template.py` as `fix: align template reference transforms`.

### Task 2: RT Join and Final Status Flow

**Files:** Modify `process_template.py:140-269`; modify `tests/test_process_template.py`.

**Interfaces:** `merge_rt(awb, rt, posisi, tabel_zona) -> DataFrame` consumes an already revised non-RT `STATUS_POD_UPDATE`.

- [ ] Write failing tests proving `Status_RT2` override, exact RT keys, seven-column expansion including `Return Date`, non-RT fallback with empty RT, Damage responsibility, and final position/OTS lookup.
- [ ] Run the targeted tests; expect wrong `Status_RT`, missing Return Date, key-cleaning matches, and empty-RT early return failures.
- [ ] Select and rename only the seven RT fields before merging; use exact nullable keys; remove the empty-RT early return; calculate `Update Status by RT` from `Status RT` then non-RT `STATUS_POD_UPDATE`; run position/zone/OTS lookups for every row.
- [ ] Re-run all template tests and expect PASS.
- [ ] Commit scoped files as `fix: align template RT status flow`.

### Task 3: Cleanup, Pipeline Order, and Verification

**Files:** Modify `process_template.py:271-637`; modify `tests/test_process_template.py`.

**Interfaces:** `reorder_columns(DataFrame) -> DataFrame` performs M cleanup/rename/reorder; `process()` retains every row.

- [ ] Write failing tests proving helper removal, final renames, retention of unlisted columns, no synthesized columns, `revise_status_pod_non_rt` preceding `merge_rt`, and duplicate AWB retention.
- [ ] Run targeted tests; expect selection/synthesis, old call order, and deduplication failures.
- [ ] Move non-RT revision before RT merge; preserve aging after OTS; remove final `TemplateSaver.deduplicate_awb`; make `reorder_columns` drop the exact `DelCol` helpers, rename final columns, reorder only available preferred columns, and append all others.
- [ ] Run `python -m pytest -v`, `python -m compileall -q process_template.py tests`, and `git diff --check`; expect zero failures/errors.
- [ ] Commit scoped files as `fix: align template pipeline and output`.
