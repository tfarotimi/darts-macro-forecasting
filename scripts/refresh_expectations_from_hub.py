"""
Write 12-month inflation expectations (cpi_exp) into data/lac_exog.xlsx from
the DDE-Data-Hub's curated expectations panel.

The hub side (DDE-Data-Hub/workflows/expectations.py) fetches the five
survey series — BCB Focus (BRA), BCCh EEE (CHL), BanRep (COL), Banxico (MEX),
BCRP (PER) — and curates them to data/curated/expectations_12m.parquet.
This script injects that panel into the {ISO}_M sheets that
load_country_exog() reads, so the Phillips-curve notebook template runs for
all five countries unchanged.

Behavior mirrors refresh_cpi_from_sources.py:
  - timestamped backup of lac_exog.xlsx to data/backups/ before writing
  - hub value wins on overlap, existing file value kept where hub has a gap
  - every other sheet in the workbook is preserved as-is
  - --dry-run to preview

Usage:
    python scripts/refresh_expectations_from_hub.py [--dry-run]

Refresh the hub side first when data is stale:
    (in DDE-Data-Hub)  python -m workflows.expectations --refetch
"""

import argparse
import datetime
import os
import shutil
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.data import load_config  # noqa: E402

CONFIG_PATH = Path("configs/cpi.yaml")

HUB_ROOT = Path(os.environ.get("DDE_HUB_ROOT", "C:/DS_ML/CEPAL/DDE-Data-Hub"))
HUB_PANEL = HUB_ROOT / "data/curated/expectations_12m.parquet"


def refresh(config_path: Path, dry_run: bool) -> None:
    if not HUB_PANEL.exists():
        sys.exit(f"Hub expectations panel not found: {HUB_PANEL}\n"
                 "Run in DDE-Data-Hub:  python -m workflows.expectations")

    config = load_config(config_path)
    exog_path = Path(config["exog"]["exog_data_path"])
    date_col = config["exog"]["date_col"]

    panel = pd.read_parquet(HUB_PANEL)
    panel["Date"] = pd.to_datetime(panel["Date"])
    print(f"Hub panel: {len(panel)} rows, countries: {sorted(panel['Code'].unique())}")

    sheets = pd.read_excel(exog_path, sheet_name=None)
    changed = {}

    for iso, grp in panel.groupby("Code"):
        sheet_name = f"{iso}_M"
        hub_s = grp.set_index("Date")["cpi_exp"].sort_index()

        if sheet_name in sheets:
            df = sheets[sheet_name].copy()
            df[date_col] = (pd.to_datetime(df[date_col])
                            .dt.to_period("M").dt.to_timestamp(how="start"))
            df = df.set_index(date_col).sort_index()
        else:
            df = pd.DataFrame(index=pd.DatetimeIndex([], name=date_col))

        full_idx = pd.date_range(
            min(df.index.min(), hub_s.index.min()) if len(df) else hub_s.index.min(),
            max(df.index.max(), hub_s.index.max()) if len(df) else hub_s.index.max(),
            freq="MS",
        )
        df = df.reindex(full_idx)
        df.index.name = date_col

        old = df["cpi_exp"] if "cpi_exp" in df.columns else pd.Series(index=df.index, dtype=float)
        merged = hub_s.reindex(df.index).combine_first(old)
        n_new = int((merged.notna() & old.isna()).sum())
        n_rev = int((merged - old).abs().gt(0.005).sum())
        df["cpi_exp"] = merged

        sheets[sheet_name] = df.reset_index()
        changed[iso] = (n_new, n_rev)

    for iso, (n_new, n_rev) in sorted(changed.items()):
        print(f"  {iso}_M: +{n_new} new cpi_exp obs, {n_rev} revised")

    if dry_run:
        print("\nDRY RUN — no file written.")
        return

    backup_dir = exog_path.parent / "backups"
    backup_dir.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = backup_dir / f"{exog_path.stem}_{stamp}{exog_path.suffix}"
    shutil.copy2(exog_path, backup)
    print(f"\nBackup written: {backup}")

    with pd.ExcelWriter(exog_path, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name, index=False)
    print(f"Saved: {exog_path}  ({len(sheets)} sheets)")


def _cli():
    parser = argparse.ArgumentParser(
        description="Inject hub-curated cpi_exp into lac_exog.xlsx {ISO}_M sheets")
    parser.add_argument("--config", default=str(CONFIG_PATH))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    refresh(Path(args.config), dry_run=args.dry_run)


if __name__ == "__main__":
    _cli()
