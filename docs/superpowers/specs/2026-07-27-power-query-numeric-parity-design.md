# Power Query Numeric Type Parity Design

## Goal

Make every numeric template output column use a real numeric value, matching
the types declared by the recorded Power Query. Values such as `'1.0` must no
longer be written as Excel text.

## Type Contract

The recorded Power Query declares these columns as `Int64.Type`:

- `QTY`
- `GOODS_VALUE`
- `INSURANCE_VALUE(+)`
- `AMOUNT`
- `AGING`
- `ETD`
- `SLA`
- `BILNOTE_AMOUNT`
- `AGING_ONGOING`
- `CORRECT_AMOUNT`

It declares these columns as `type number`:

- `WEIGHT`
- `STATUS_LATITUDE`
- `STATUS_LONGITUDE`

The derived `CLOSING_OTS` column is also numeric and contains integer closing
day values.

## Conversion Boundary

`TemplateProcessor` will own a
`convert_power_query_numeric_columns(df: pd.DataFrame) -> pd.DataFrame` stage.
It runs after final schema selection and date conversion, but before output
splitting and writing.

Keeping the conversion at the final template boundary avoids changing status
joins or intermediate query files. Both Excel and CSV template output receive
the same typed DataFrame.

## Input Normalization

For each contracted numeric column:

1. Preserve null and blank values as missing.
2. Trim surrounding whitespace from string values.
3. Remove leading apostrophes used as spreadsheet text guards.
4. Parse the remaining value with pandas numeric conversion.

Integer columns accept integral representations such as `1`, `1.0`, and
`'1.0`. They reject non-integral values such as `1.5`.

Decimal-capable columns accept integers and decimals such as `1`, `1.0`, and
`0.5`.

No thousands-separator or locale guessing is introduced.

## Validation and Errors

Conversion is strict:

- nonnumeric nonblank values cause `ValueError`;
- fractional values in integer columns cause `ValueError`;
- the error identifies the column and includes a small sample of invalid
  source values;
- missing contracted columns continue to be handled by the existing exact
  217-column schema validation.

The pipeline will not silently replace invalid numeric values with null.

## Output Semantics

Integer-contract columns and `CLOSING_OTS` are stored using pandas nullable
integer semantics during processing. Decimal-capable columns are stored using
pandas nullable floating-point semantics.

Before Excel writing, missing values continue to become `None`. Nonmissing
integer values are written as numeric Excel cells without a decimal suffix or
leading apostrophe. Decimal-capable values are written as numeric Excel cells
and retain meaningful fractional values.

## Testing

Automated tests will verify:

- apostrophe-prefixed and decimal-looking integral strings become integers;
- decimal-capable columns retain fractional values;
- blanks and nulls remain missing;
- nonnumeric input raises with the column and offending value;
- fractional input in an integer column raises;
- the `process()` pipeline invokes numeric conversion before output writing;
- a small Excel output contains numeric cells for representative integer and
  decimal columns rather than text cells;
- all existing schema, RT, date, duplicate, and memory-safety tests remain
  passing.

## Out of Scope

- Numeric conversion in Step 1 or intermediate processed-status CSV files.
- Locale-specific thousands or decimal separators.
- Changing numeric business calculations.
- Regenerating existing historical CLOSE files as part of this code change.
