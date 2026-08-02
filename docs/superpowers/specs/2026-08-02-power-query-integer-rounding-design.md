# Power Query Integer Rounding Design

## Problem

The Python numeric conversion rejects fractional values in columns declared as
`Int64.Type` by Power Query. Power Query instead converts fractional values to
64-bit integers using `RoundingMode.ToEven` by default. This mismatch stops the
Load IT pipeline when valid source values such as `145795.7` occur in
`BILNOTE_AMOUNT`.

## Scope

Apply the same conversion behavior to both repositories:

- `D:\RYAN\Python Scripts\Bot Update DB DS\process_template.py`
- `D:\RYAN\Python Scripts\Bot Load IT\process_template.py`

The integer columns covered are exactly:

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
- `CLOSING_OTS`

`WEIGHT`, `STATUS_LATITUDE`, and `STATUS_LONGITUDE` remain `Float64` and are
not rounded.

## Design

Continue normalizing Excel text guards and parsing values with
`pandas.to_numeric`. Continue rejecting populated values that cannot be parsed
as numbers. For integer columns, replace the fractional-value rejection with
pandas `round()`, whose default half-to-even behavior matches Power Query's
default `RoundingMode.ToEven`, then cast the result to nullable `Int64`.

Missing values remain missing. Numeric columns declared as Power Query
`type number` continue to be cast directly to nullable `Float64` without
rounding.

## Verification

Update the source repository's regression tests to prove:

- ordinary fractional integers are rounded to the nearest integer;
- midpoint values use half-to-even (`2.5 -> 2`, `3.5 -> 4`);
- negative midpoint behavior is symmetric;
- `WEIGHT` retains its fractional value;
- nonnumeric populated values are still rejected;
- the complete test suite remains green.

Run the same focused conversion against the copied implementation in Load IT
to confirm both repositories produce identical results.

## Exclusions

The DataFrame fragmentation warning and date-parser future warnings are not the
cause of this failure and are not changed by this fix.
