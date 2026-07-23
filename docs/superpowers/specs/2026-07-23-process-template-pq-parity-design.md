# Process Template Power Query Parity Design

## Goal

Make `process_template.py` reproduce the template Power Query recorded in
`data/pq_codes/process_template`, while retaining the Python aging/career
calculation and existing file-output features as deliberate enhancements.

## Pipeline Order

Use the same logical order as the M query:

1. AWB destination, attempt, undel, period, shipper, user, and POD lookups.
2. Non-RT status revisions for Ring 1/Ring 2 and BCA Hold WH.
3. Full RT join and RT status override.
4. Position, responsibility, last-status location, and OTS grouping.
5. OTS period and closing calculations.
6. Python aging/career enhancement.
7. Power Query helper cleanup, final renames, and reorder.
8. Existing output conversion and saving behavior.

## Exact Lookups

Destination, undel, shipper, user, POD CCC, RT, position, OTS, and last-status
zone lookups use exact nullable text keys. Do not trim, remove apostrophes,
replace null keys with empty strings, or remove duplicate reference rows.
Duplicate matches expand output rows as Power Query nested joins do.

The RT join selects only `ORIGIN`, `Status_RT2`, `DEST_REV`, `CEK_MANIFEST`,
`Return Date Ongoing`, `CODING`, and `RECEIVED/REASON`, with the output names
recorded in the M expansion. `Status_RT2` is the RT override value and
`Return Date Ongoing` becomes `Return Date`.

## AWB and Reference Transformations

- Preserve destination and KOE/AMI regional rules.
- Preserve last/second/first attempt precedence for `CODING_UNDEL`.
- Map all explicitly expanded shipper fields, including the available industry
  source variant to `CUST_INDUSTRY`.
- Keep `UNIT` and `DEPT` null fallback as `NON CCC`.
- Use Sunday-based week numbering for `PERIODE_WEEK`, matching the recorded
  Power Query `Date.WeekOfYear` default used by this workflow.

## RT and Empty-RT Behavior

Non-RT status is calculated before joining RT. A non-null `Status_RT2` replaces
it; otherwise the non-RT status remains. Position and OTS lookups execute even
when RT has zero rows, so empty RT behaves like a left join with no matches.

The final status column is the renamed `Update Status by RT`, not the temporary
non-RT `STATUS_POD_UPDATE`.

## Output Semantics

Remove the exact M helper columns, rename `Update Status by RT` to
`STATUS_POD_UPDATE` and `Posisi 4` to `RESPONCIBILITY`, then reorder available
columns. Do not synthesize absent columns, discard unlisted columns, or
deduplicate AWBs.

Retain Excel/CSV writing, splitting, date normalization for saved output, and
the `TemplateSaver` integration except for final AWB deduplication.

## Deliberate Enhancement

Keep `add_aging_carrer()` and its holiday-aware calculations. The M query's
initial null aging/career columns remain useful inputs, but Python may populate
them after the Power Query-equivalent status and lookup stages.

## Testing

Add focused pytest coverage for pipeline order, Status_RT2 selection, exact and
duplicate-expanding joins, Return Date mapping, empty RT fallback, shipper
industry mapping, Sunday week boundaries, output helper cleanup/reorder, AWB
retention, and continued aging/career behavior. Run the complete suite, Python
compilation, and `git diff --check` before completion.

## Non-goals

- Removing or weakening the aging/career enhancement.
- Changing Excel/CSV saving and splitting behavior beyond AWB deduplication.
- Editing the recorded Power Query files or unrelated processors.
