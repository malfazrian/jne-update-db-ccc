# Null-Safe RT Merge Design

## Goal

Prevent template generation from creating billion-row null-to-null joins while
preserving exact Power Query-style matches and duplicate expansion for valid RT
keys.

## Root Cause

`data/rt/all_rt.csv` is a one-column request list containing
`CONNOTE_RETURN_RT`, but `RTStatusProcessor.load_rt_files()` loads every CSV in
the directory. Concatenation creates 71,546 RT rows without `AWB`, hence null
`AWB - Copy`. Pandas then matches those null keys against null
`CONNOTE_RETURN_RT` rows, producing a Cartesian product.

## Source Validation

`RTStatusProcessor.load_rt_files()` will validate every CSV after cleaning its
headers. A valid RT result file must contain `AWB`. Files without it are skipped
and reported with filename and missing required columns. If no valid files
remain, the method returns an empty DataFrame using its existing behavior.

## Null-Safe Template Join

`TemplateProcessor.merge_rt()` will never send null or empty keys into
`DataFrame.merge`. It will:

1. preserve the original left-row order with a temporary stable row identifier;
2. merge only AWB rows whose `CONNOTE_RETURN_RT` is non-null/non-empty against RT
   rows whose `AWB - Copy` is non-null/non-empty;
3. return unmatched/null-key AWB rows once, with null RT expansion fields;
4. preserve duplicate expansion for equal non-empty keys;
5. remove temporary identifiers before later processing.

Whitespace and apostrophes remain significant; valid-key matching stays exact.

## Join Size Guard

Before the non-empty merge, estimate output matches using key frequency counts.
If the projected matched rows exceed 10,000,000 or 20 times the number of left
rows (whichever limit is larger), raise `ValueError` with the projected size and
largest contributing duplicate keys. This guard targets accidental many-to-many
explosions while allowing ordinary duplicate expansion.

## Diagnostics

Logs will report skipped invalid RT files and counts of null/empty join keys
excluded from matching. The existing date parsing warning is outside this
failure's scope.

## Testing

Add pytest coverage for invalid-schema CSV filtering, null keys remaining single
unmatched rows, exact non-empty matches, valid duplicate expansion, stable row
order, and the oversized-join guard. Run the complete suite, Python compilation,
and `git diff --check` before completion.

## Non-goals

- Changing RT business transformations or valid key normalization.
- Deduplicating valid RT records.
- Changing date parsing behavior.
- Editing input files or recorded Power Query files.
