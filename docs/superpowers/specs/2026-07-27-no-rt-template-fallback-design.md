# No-RT Template Fallback Design

## Goal

Allow Step 6 template generation to complete when Step 1 finds no RT numbers.
The resulting template must use non-RT status logic, retain the existing
217-column contract, and leave RT-derived fields empty.

## Root Cause

`update_db.main()` initializes `processed_rt_df` to `None`. When
`all_rt_numbers` is empty, Steps 2–5 are skipped and the value remains
`None`. Step 6 passes it to `TemplateProcessor`, whose `process()` method calls
`self.df_rt.copy()` and raises `AttributeError`.

The existing exact-coverage guard would also reject nonempty left-side RT keys
when the right RT dataset is intentionally empty.

## Orchestration Behavior

`update_db.main()` will initialize `processed_rt_df` as an empty
`pd.DataFrame`, not `None`. Therefore Step 6 receives a consistent DataFrame
contract whether Steps 2–5 run or not.

When `TOTAL RT FOUND` is zero:

- Steps 2–5 remain skipped;
- no RT query or RT result file is required;
- Step 6 proceeds for every processed-status file.

## Template Boundary Defense

`TemplateProcessor` will defensively normalize `df_rt=None` to an empty
DataFrame. This protects direct callers and resume utilities without weakening
the normal DataFrame API.

`df_awb=None` is not accepted because template generation requires AWB data.

## Empty-RT Merge Semantics

An RT dataset with no valid `AWB - Copy` keys is treated as an intentional
non-RT fallback only when the dataset itself has no valid RT keys.

In that case:

- every AWB row is retained exactly once;
- no null or empty keys match;
- `Status RT` and all selected RT fields remain missing;
- `Update Status by RT` falls back to the existing non-RT
  `STATUS_POD_UPDATE`;
- downstream position, responsibility, zone, OTS, date, numeric, schema, and
  OPEN/CLOSE logic continue normally;
- the processor prints a diagnostic stating that the RT dataset is empty and
  non-RT fallback is being used.

## Coverage Validation

The exact-coverage error remains active when the RT dataset contains at least
one valid right-side key but none of the nonempty left-side keys match. This
continues to detect stale or malformed populated RT data.

The coverage error is skipped only when there are no valid RT lookup keys at
all. Partial coverage behavior remains unchanged.

## Error Handling

- `None` RT input becomes an empty DataFrame.
- Empty RT input does not raise zero-coverage errors.
- Populated but zero-match RT input still raises with unmatched samples.
- Existing duplicate expansion and projected join-size protection remain
  unchanged for populated RT data.

## Testing

Automated tests will verify:

- `TemplateProcessor.process()` accepts `df_rt=None` without calling
  `.copy()` on `None`;
- `merge_rt()` with a nonempty `CONNOTE_RETURN_RT` and an empty RT DataFrame
  retains the row and uses the non-RT status;
- RT output fields remain missing during fallback;
- the empty-RT diagnostic is emitted;
- populated RT with zero exact coverage still raises;
- `update_db.main()` supplies an empty DataFrame to Step 6 when no RT numbers
  are found, using a focused orchestration test;
- the full existing test suite remains passing.

## Out of Scope

- Querying historical RT data when Step 1 finds none.
- Reusing stale RT result files from previous runs.
- Changing how RT numbers are identified in Step 1.
- Changing non-RT business status logic.
