# Durable Run Logging Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve log output when the bot is closed mid-run and record terminal run status whenever Python can handle the shutdown.

**Architecture:** Make `DualLogger` durable and explicitly closable, then put a small lifecycle wrapper around the existing pipeline. Start logging before startup work and always restore process streams.

**Tech Stack:** Python 3, pytest, standard-library subprocess and signal handling.

## Global Constraints

- Do not change the data-processing pipeline behavior.
- A forceful, uncatchable kill may omit the ending marker.
- Every completed logger write must be flushed to disk.

---

### Task 1: Durable Logger

**Files:**
- Modify: `logger.py`
- Create: `tests/test_logger.py`

**Interfaces:**
- Consumes: a filesystem path and text passed to `DualLogger.write(message)`.
- Produces: `DualLogger.close()` and durable writes.

- [ ] **Step 1: Write failing durability and idempotent-close tests**

Create a subprocess using `DualLogger`, wait until it prints a sentinel, kill
it, and assert the logfile contains the pre-kill message. Call `close()` twice
and assert it does not raise.

- [ ] **Step 2: Run the focused tests and verify failure**

Run: `python -m pytest tests/test_logger.py -v`

Expected: durability or close-interface test fails against the existing class.

- [ ] **Step 3: Implement minimal durability lifecycle**

Flush the logfile after every write, guard operations after close, and make
`close()` flush and close exactly once.

- [ ] **Step 4: Run focused tests**

Run: `python -m pytest tests/test_logger.py -v`

Expected: PASS.

### Task 2: Run Lifecycle Status

**Files:**
- Modify: `update_db.py`
- Modify: `tests/test_logger.py`

**Interfaces:**
- Consumes: the existing pipeline callable.
- Produces: `run_with_logging(pipeline, log_path)` with `COMPLETED`,
  `INTERRUPTED`, and `FAILED` markers.

- [ ] **Step 1: Write failing lifecycle tests**

Exercise success, `KeyboardInterrupt`, and ordinary exception callables,
asserting markers are durable and exceptions are re-raised.

- [ ] **Step 2: Run tests and verify failure**

Run: `python -m pytest tests/test_logger.py -v`

Expected: FAIL because `run_with_logging` does not exist.

- [ ] **Step 3: Implement lifecycle wrapper and early startup**

Add the wrapper, remove late logger setup from `main()`, and invoke `main`
through the wrapper under `if __name__ == "__main__"`.

- [ ] **Step 4: Run all tests**

Run: `python -m pytest -v`

Expected: all tests PASS.

