"""
Merge-safe writer for the multi-sheet exog workbook (data/lac_exog.xlsx).

The workbook can hold columns that the calling script does not regenerate (cpi_exp
comes from the hub, er_yoy from fetch_er_yoy.py, and so on). Writing it
with a bare pd.ExcelWriter(path) replaces the whole file with only the sheets
being written, silently destroying everything else. merge_into_workbook()
instead:

  - keeps every sheet it was not given, verbatim
  - for a sheet it was given, outer-joins on the date column: columns in the
    new frame replace same-named columns, all other columns are kept
  - writes a timestamped backup to <data dir>/backups/ before writing
  - with dry_run=True, reports the per-sheet column changes and writes nothing
"""

import datetime
import shutil
from pathlib import Path

import pandas as pd


def _to_dated(df: pd.DataFrame, date_col: str) -> pd.DataFrame:
    df = df.copy()
    if date_col in df.columns:
        df[date_col] = pd.to_datetime(df[date_col])
        df = df.set_index(date_col)
    df.index = pd.to_datetime(df.index)
    df.index.name = date_col
    return df.sort_index()


def failures_to_flag(path, failed_labels, existing_only):
    """The failed fetches worth a warning: under existing_only, only covariates
    the workbook actually holds (a failed candidate that was never adopted, like
    GSCPI, changes nothing the pipeline reads)."""
    if not existing_only or not Path(path).exists():
        return sorted(failed_labels)
    held = {c for df in pd.read_excel(path, sheet_name=None, nrows=0).values() for c in df.columns}
    return sorted(l for l in failed_labels if l in held)


def merge_into_workbook(path, new_sheets: dict, date_col: str = "date",
                        dry_run: bool = False, existing_only: bool = False) -> None:
    """Merge {sheet_name: DataFrame (date-indexed or with a date column)} into
    the workbook at `path`, preserving all other sheets and columns.

    existing_only=True refreshes values of columns that are already in the
    workbook and never adds a sheet or column — so a routine refresh cannot
    silently change the pipeline's candidate covariate set. This includes the
    `*_raw` level sheets (global_M_raw, {ISO}_M_raw) the pipeline reads."""
    path = Path(path)
    existing = pd.read_excel(path, sheet_name=None) if path.exists() else {}
    out = dict(existing)

    if existing_only:
        new_sheet_names, new_col_count, new_col_names = [], 0, set()
        filtered = {}
        for name, new in new_sheets.items():
            if name not in existing:
                new_sheet_names.append(name)
                continue
            cols = [c for c in new.columns if c in existing[name].columns and c != date_col]
            extra = [c for c in new.columns if c not in existing[name].columns and c != date_col]
            new_col_count += len(extra)
            new_col_names.update(extra)
            if cols:
                filtered[name] = new[cols]
        if new_sheet_names or new_col_count:
            print(f"  [existing-only] NOT adopted: {len(new_sheet_names)} new sheet(s), "
                  f"{new_col_count} new column(s) ({', '.join(sorted(new_col_names)) or '-'}). "
                  "Pass --adopt-new-covariates to add them.")
        new_sheets = filtered

    for name, new in new_sheets.items():
        new = _to_dated(new, date_col)
        if name in existing:
            old = _to_dated(existing[name], date_col)
            kept = [c for c in old.columns if c not in new.columns]
            merged = old[kept].join(new, how="outer")
            # Preserve the original column order, new columns appended.
            order = [c for c in old.columns if c in merged.columns] + \
                    [c for c in new.columns if c not in old.columns]
            merged = merged[order]
            replaced = [c for c in new.columns if c in old.columns]
            added = [c for c in new.columns if c not in old.columns]
            print(f"  {name}: replaced {replaced or '-'}, added {added or '-'}, "
                  f"kept {kept or '-'}")
        else:
            merged = new
            print(f"  {name}: new sheet {list(new.columns)}")
        out[name] = merged.reset_index()

    untouched = sorted(set(existing) - set(new_sheets))
    print(f"  {len(untouched)} other sheet(s) preserved unchanged")

    if dry_run:
        print("\nDRY RUN — no file written.")
        return

    if path.exists():
        backup_dir = path.parent / "backups"
        backup_dir.mkdir(exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = backup_dir / f"{path.stem}_{stamp}{path.suffix}"
        shutil.copy2(path, backup)
        print(f"\nBackup written: {backup}")

    try:
        with pd.ExcelWriter(path, engine="openpyxl") as xw:
            for name, df in out.items():
                df.to_excel(xw, sheet_name=name, index=False)
    except PermissionError:
        raise SystemExit(f"Permission denied writing {path} — close it in Excel "
                         "and rerun (the backup above is untouched).")
    print(f"Saved: {path}  ({len(out)} sheets)")
