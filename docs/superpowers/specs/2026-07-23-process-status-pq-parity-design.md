# Process Status Power Query Parity Design

## Goal

Make `process_status.py` reproduce the transformations recorded in
`data/pq_codes/process_status/main.txt`, except that Python continues to accept
one CSV or multiple CSVs with its current encoding/quote handling and continues
to mask `CONTACT` and `NOTELP` as `*****`.

## Input Behavior

Keep the existing file-or-directory loader, encoding fallbacks, pandas CSV
parsing, and header cleanup. Preserve nullable AWB values instead of converting
them to the literal string `"nan"`. Remove AWB deduplication because the Power
Query retains every input row.

## Lookup Behavior

Perform exact left joins from `NEWCODING` and `IREG_CODE` to `POD_CODE`. Do not
trim join keys, replace null keys with empty strings, or remove reference rows.
Duplicate reference keys must expand rows in the same way as Power Query nested
join expansion.

## Revision Behavior

Retain the existing staged status calculations, but make the revision chain
match the M conditions exactly:

- `Revisi Status Origin` treats both null and `Auto Closed Origin (CL1)` as
  revisable and requires `AWB_CANCEL` to be null for the CL1, X-Ray, and
  `CEK_MANIFEST` branches.
- Date comparisons use temporary normalized date Series. They do not replace
  `DATE_RUNSHEET` or `TGL_TARIK_REPORT` in the output.
- Hold-WH detection uses nullable string operations without modifying
  `CONFIRM_SHIPMENT_UNDEL`.
- After irregularity revision, `On Forward Destination` becomes
  `On Forward Destination (Origin)` when inbound is null and transit date is
  present; all other such rows become `On Forward Destination (Uninbound)`.

## Output Behavior

Remove only the helper/revision columns explicitly removed by the M query.
Apply `Table.ReorderColumns` semantics: preferred columns move to the front and
all unlisted input columns remain afterward in their existing order.

## Testing

Add focused pytest coverage for:

- retaining duplicate and null AWBs;
- exact lookup keys and duplicate lookup expansion;
- every meaningful Status Origin guard involving CL1 and `AWB_CANCEL`;
- both final OFD results;
- preservation of datetime values and nullable undel confirmation;
- reorder-with-retention output semantics;
- continued contact masking.

Run the focused tests, the complete pytest suite, Python compilation, and
`git diff --check` before completion.

## Non-goals

- Changing multi-CSV support, encoding fallback, or pandas quote parsing.
- Exposing original contact or telephone values.
- Refactoring unrelated processors or changing the recorded M files.
