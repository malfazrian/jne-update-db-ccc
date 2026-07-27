# Power Query Template Parity Design

## Goal

Make Python template output match the recorded Power Query contract while
retaining the Python pipeline's own daily AWB population. The output must:

- contain exactly the 217 Power Query columns in the same order;
- store `DATE` as the date component of `TGL_ENTRY`, without time-of-day;
- populate RT-derived fields through the same logical exact-key relationship
  used by Power Query.

The existing null-safe merge and projected join-size guard remain in place.

## Output Schema

`TemplateProcessor.reorder_columns()` owns the final schema contract. It will
select only the recorded 217 Power Query columns and return them in that exact
order. Columns present upstream but absent from the Power Query list, including
`LAST_OFFICE_DATE`, `LAST_WAREHOUSE_DATE`, `STATUS_WEB`, and `SOURCE_FILE`,
will not appear in template output.

If a required Power Query output column is absent, processing will fail with a
clear error listing the missing columns. It will not silently emit fewer than
217 columns.

## DATE Semantics

`DATE` is derived from parsed `TGL_ENTRY` and normalized to midnight. This
preserves a pandas/Excel date-compatible value while removing the time
component, equivalent to Power Query `Date.From([TGL_ENTRY])`.

`PERIODE_OTS` and `CLOSING_OTS` continue to use the day extracted from this
normalized value.

## RT Key Canonicalization

Power Query joins `CONNOTE_RETURN_RT` to `Full RT[AWB - Copy]` using an exact
left join. Python will keep the same exact join at the template boundary.

`RTStatusProcessor` is responsible for producing a canonical `AWB - Copy`:

- null or empty AWB produces a null key;
- an AWB containing an apostrophe uses the portion after the first
  apostrophe, matching the recorded extraction behavior;
- an AWB already expressed as a plain RT connote (for example
  `RTSUB26033876638`) is retained as-is;
- surrounding whitespace is removed from the produced key.

No fuzzy or partial matching is introduced in `TemplateProcessor`.

## RT Coverage Validation

Before the RT merge, `TemplateProcessor` will report:

- count of non-empty `CONNOTE_RETURN_RT` rows;
- count of those rows whose key exists in RT data;
- unmatched count and a small sample of unmatched keys.

If the left side contains at least one non-empty RT key but no keys match at
all, processing raises a descriptive `ValueError`. This prevents a successful
looking template whose RT fields are entirely blank because the RT input is
missing, stale, or malformed.

Partial coverage is allowed and reported because Power Query's left join also
permits unmatched RT connotes.

## Data Flow

1. `RTStatusProcessor` loads only valid RT result CSVs.
2. It creates canonical `AWB - Copy` values and writes the processed RT result.
3. `TemplateProcessor` canonicalizes data types but does not alter key text.
4. It validates exact-key coverage, applies the existing null-safe guarded
   merge, and derives RT-dependent status fields.
5. It normalizes `DATE`.
6. It selects exactly the 217-column Power Query schema.
7. Existing output splitting and Excel writing continue unchanged.

## Error Handling

- Invalid RT source CSVs continue to be skipped with a diagnostic.
- A non-empty template RT-key population with zero exact coverage raises before
  output is written.
- Missing required final columns raise before output is written.
- Duplicate valid RT keys retain Power Query-compatible row expansion, subject
  to the existing projected-size safety guard.
- Null and empty keys never match one another.

## Testing

Automated tests will verify:

- plain RT AWBs and apostrophe-delimited AWBs create canonical
  `AWB - Copy` values;
- null and empty AWBs remain unmatched;
- exact RT matches populate `ORIGIN RT`, `DEST RT`, `CODING_RT`,
  `RECEIVED/REASON_RT`, and `Return Date`;
- zero coverage with non-empty template RT keys raises a descriptive error;
- partial coverage remains valid;
- `DATE` is normalized to midnight;
- final schema contains exactly the recorded 217 columns in the recorded order
  and excludes all upstream extras;
- existing duplicate expansion, row ordering, null safety, and join guard tests
  remain passing.

## Out of Scope

- Changing daily OPEN/CLOSE population logic.
- Fuzzy RT matching.
- Changing contact masking.
- Removing the existing aging/career enhancement.
- Regenerating historical output files as part of the code change.
