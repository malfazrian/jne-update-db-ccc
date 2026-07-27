# DEST RT Null Preservation Design

## Problem

When RT data is absent, `DEST RT 2` contains a genuine pandas missing value.
The current `np.where` expression mixes that value with text and converts the
missing value into the literal string `"nan"` in `DEST RT`.

## Scope

Change only the derivation of `DEST RT` in `TemplateProcessor.merge_rt`.
Existing RT matching, fallback behavior, output schema, and all other fields
remain unchanged.

## Design

Copy `DEST RT 2` into `DEST RT` using pandas assignment so missing values retain
their native missing representation. Build a null-safe boolean mask for rows
whose `DEST RT 2` equals `CCC`, then overwrite only those rows with
`CGK10000`.

## Expected Behavior

- A missing `DEST RT 2` produces a genuinely missing `DEST RT`, not `"nan"`.
- `DEST RT 2 = "CCC"` produces `DEST RT = "CGK10000"`.
- Any other populated `DEST RT 2` value is preserved unchanged.

## Verification

Extend the empty-RT regression test to assert that `DEST RT` is missing. Keep
the existing test that verifies the `CCC` mapping, and run the focused template
tests followed by the full test suite.
