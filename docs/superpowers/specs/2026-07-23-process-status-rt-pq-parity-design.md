# Process Status RT Power Query Parity Design

## Goal

Make `process_status_rt.py` reproduce the intended transformations recorded in
`data/pq_codes/process_status_rt/main.txt`, except for two deliberate Python
behaviors: processing every CSV in the configured folder and masking `CONTACT`
and `NOTELP` with `*****`.

## Interpretation of the Power Query Record

The recorded M query references `ORG_DEST` before creating it. The Python
implementation will calculate the equivalent origin/destination comparison
before calculating `OM_HVO`, so the intended fallback to `1ST_HVO_DATE` is
executable.

The recorded `posisi_ref.txt` appears to be a duplicate of the Status POD query
and does not expose the `Status` and `Status_RT` columns required by `main.txt`.
The existing Python position reference input and `posisisis` sheet remain the
source for that lookup.

## Behavioral Changes

- Preserve Power Query-style null semantics in status calculations. Missing
  `HVI_NO`/`DEST` values must not be treated as matching strings.
- Reproduce the revision chain for missing Status POD and irregularity lookup
  values, including the explicit `Status Irregularity <> "Tidak Lolos X-Ray"`
  branch.
- Do not trim or replace `IREG_CODE` values solely for the irregularity join,
  because the recorded Power Query performs an exact join.
- Implement `OM_HVO`, including its `1ST_HVO_DATE` intracity fallback, before
  choosing `HBG_DATE` for `OM/HVO/HBG Date RT`.
- Reproduce the final `Cek Inbound Banmas` value, including
  `On Forward from <AREA_HVO>`.
- Match `Table.ReorderColumns` semantics: put the recorded columns first while
  retaining unlisted source columns afterward. Exclude only columns explicitly
  removed by the M query and its temporary calculation columns. Preserve the
  Python-only masking and multi-file source.
- Reproduce `Text.AfterDelimiter` semantics for valid AWBs. For delimiter-free
  AWBs, return a missing value instead of aborting the entire multi-file batch;
  this is the safe tabular equivalent of a Power Query cell error.
- Preserve existing Power Query formulas whose later branches are unreachable,
  including `IM/HVI Date RT` effectively using only
  `INBOUND_MANIFEST_DATE`.

## Structure

Keep the existing `RTStatusProcessor` stages. Add small internal helpers only
where they make Power Query null/condition semantics explicit. Avoid unrelated
refactoring.

## Testing

Add focused pytest tests against in-memory DataFrames for:

- null-safe inbound status;
- revision-chain behavior with missing lookup values;
- exact irregularity lookup behavior;
- `OM_HVO`/HBG date precedence;
- Banmas and on-forward labeling;
- AWB extraction and preserved masking;
- final output ordering and retention of unlisted source columns.

Run the focused test file, then the complete available test suite and a Python
compile check.

## Non-goals

- Changing the multi-CSV loader.
- Exposing real contact or telephone data.
- Repairing the recorded M files.
- Modifying unrelated processing modules.
