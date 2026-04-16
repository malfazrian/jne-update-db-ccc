import sys
import pandas as pd


def check_status_update(path1: str, path2: str, status_column: str, verbose: bool = False, output_csv: str = None) -> None:
    """Compare the ``{status_column}`` column between two files keyed on ``AWB``.

    The diff is performed on the ``AWB`` column.  Rows present in one side but
    missing on the other still appear in the result with ``NaN`` values.  A
    short summary is printed to the console; if ``verbose`` is ``True`` the
    result also shows counts of AWBs unique to each file and a small sample of
    mismatched rows.  If ``output_csv`` is provided, the full mismatch table
    is saved to that path.
    """

    # helper that can load either an Excel workbook or a CSV file.  pandas
    # normally guesses the engine from the file extension, but supplying a CSV
    # path to ``read_excel`` triggers the error you encountered.  dispatch
    # ourselves so voicemail can easily be done on other tabular formats later.
    def _load(path: str) -> pd.DataFrame:
        lower = path.lower()
        if lower.endswith(".csv"):
            return pd.read_csv(path, dtype=str)
        try:
            return pd.read_excel(path, dtype=str)
        except ValueError:
            # fallback for whatever weird file the user gave us
            return pd.read_csv(path, dtype=str)

    df1 = _load(path1)
    df2 = _load(path2)

    for df, name in ((df1, "first"), (df2, "second")):
        missing = [c for c in ("AWB", status_column) if c not in df.columns]
        if missing:
            raise ValueError(f"{name} file is missing required columns: {missing}")

    merged = (
        df1[["AWB", status_column]]
        .merge(
            df2[["AWB", status_column]],
            on="AWB",
            how="outer",
            suffixes=("_1", "_2"),
            indicator=True,
        )
    )

    total = len(merged)
    only1 = merged[merged["_merge"] == "left_only"].shape[0]
    only2 = merged[merged["_merge"] == "right_only"].shape[0]
    mismatches = merged[merged[f"{status_column}_1"] != merged[f"{status_column}_2"]]

    print(f"Compared {total} unique AWB(s)")
    print(f"  present only in first file : {only1}")
    print(f"  present only in second file: {only2}")
    print(f"  mismatched statuses        : {len(mismatches)}")

    if mismatches.empty:
        print("All Status_RT values agree for AWBs that appear in both files.")
        return

    # verbose output gives the full mismatch table, otherwise just a sample
    if verbose:
        print(mismatches[["AWB", f"{status_column}_1", f"{status_column}_2", "_merge"]])
    else:
        print("Sample mismatches (use --verbose to see all):")
        print(mismatches[["AWB", f"{status_column}_1", f"{status_column}_2", "_merge"]].head())

    # save mismatches to CSV if requested
    if output_csv:
        mismatches.to_csv(output_csv, index=False)
        print(f"Mismatch details saved to {output_csv}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Compare Status_Update columns between two files.")
    parser.add_argument("file1", nargs="?", help="Path to first file (CSV or Excel)")
    parser.add_argument("file2", nargs="?", help="Path to second file (CSV or Excel)")
    parser.add_argument("output_csv", nargs="?", help="Optional path to save mismatch CSV")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show all mismatches instead of sample")

    args = parser.parse_args()

    if args.file1 and args.file2:
        filepath1, filepath2 = args.file1, args.file2
        output_csv = args.output_csv
    else:
        parser.error("file1 and file2 are required. Use --help for usage info.")

    check_status_update(filepath1, filepath2, status_column=status_column, verbose=True, output_csv=output_csv)
