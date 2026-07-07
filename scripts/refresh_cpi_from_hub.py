"""
Refresh the country CPI columns of data/lac_cpi.xlsx from the DDE-Data-Hub's
cached Alphacast LAC-5 pull (dataset 46004).

The hub's monthly report pipeline already downloads CPI YoY for all LAC
countries (1-day cache TTL). This script reuses that cache instead of the
manual copy-paste from the working file, so the forecasting target stays in
sync with the data hub.

What it touches / preserves:
    - UPDATED:   the 33 ISO-3 country columns. Precedence is vintage-aware:
                 the hub value wins only in the trailing --hub-wins-months
                 window (default 24), where source revisions are current and
                 the manual process copied from the same Alphacast feed.
                 For older history the existing file value wins — it comes
                 from the CEPAL working copy, whose historical vintage
                 materially diverges from Alphacast for several countries
                 (observed 2026-07: HTI up to 10.7pp, GUY 16pp, ARG 5pp).
                 Hub values fill NaN gaps at any date.
    - EXTENDED:  the date index, forward to the hub's latest month
    - PRESERVED: everything else verbatim — md_* published medians, R01/R02/
                 SUR10/CEN09/CEN10/CAR13/R07 aggregates, PMC_* columns.
                 (Those come from the CEPAL working copy, not Alphacast, and
                 are spliced by src/output.py; they simply stay NaN for new
                 months until the working copy is refreshed.)

A timestamped backup of lac_cpi.xlsx is written to data/backups/ before any
write.

Usage:
    python scripts/refresh_cpi_from_hub.py            # refresh in place
    python scripts/refresh_cpi_from_hub.py --dry-run  # report only, no write

If the hub cache is stale (> --max-age-days), refresh it first from the
DDE-Data-Hub repo:  python report.py run --no-email --no-open
"""

import argparse
import datetime
import json
import os
import shutil
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.data import load_config  # noqa: E402

CONFIG_PATH = Path("configs/cpi.yaml")

# Location of the DDE-Data-Hub repo checkout. Override on other machines with
# the DDE_HUB_ROOT env var or the --hub-root CLI flag.
HUB_ROOT = Path(os.environ.get("DDE_HUB_ROOT", "C:/DS_ML/CEPAL/DDE-Data-Hub"))
HUB_CACHE = HUB_ROOT / "data/cache/46004_LAC_5/46004_LAC_5.parquet"
HUB_STATE = HUB_ROOT / "data/cache/46004_LAC_5/state/state_obj.json"

# Hub (Alphacast) country names -> ISO-3 codes used in lac_cpi.xlsx.
# Includes English/Spanish spelling variants seen across dataset vintages.
NAME_TO_ISO = {
    "Argentina": "ARG", "Bolivia": "BOL", "Brasil": "BRA", "Brazil": "BRA",
    "Chile": "CHL", "Colombia": "COL", "Ecuador": "ECU", "Paraguay": "PRY",
    "Perú": "PER", "Peru": "PER", "Uruguay": "URY", "Venezuela": "VEN",
    "Costa Rica": "CRI", "Cuba": "CUB", "El Salvador": "SLV",
    "Guatemala": "GTM", "Haití": "HTI", "Haiti": "HTI",
    "Honduras": "HND", "México": "MEX", "Mexico": "MEX",
    "Nicaragua": "NIC", "Panamá": "PAN", "Panama": "PAN",
    "República Dominicana": "DOM", "Dominican Republic": "DOM",
    "Antigua y Barbuda": "ATG", "Antigua and Barbuda": "ATG",
    "Bahamas": "BHS", "Barbados": "BRB", "Belice": "BLZ", "Belize": "BLZ",
    "Dominica": "DMA", "Granada": "GRD", "Grenada": "GRD",
    "Guyana": "GUY", "Jamaica": "JAM",
    "Saint Kitts y Nevis": "KNA", "Saint Kitts and Nevis": "KNA",
    "San Vicente y las Granadinas": "VCT",
    "Saint Vincent and the Grenadines": "VCT",
    "Santa Lucía": "LCA", "Saint Lucia": "LCA",
    "Suriname": "SUR", "Trinidad y Tobago": "TTO",
    "Trinidad and Tobago": "TTO",
}

# Threshold for reporting an overlapping value as a revision. The manual file
# holds hand-rounded (2 dp) copies of the same source, so differences below
# 0.01 are rounding noise, not data revisions.
REVISION_TOL = 0.01


def load_hub_cpi() -> pd.DataFrame:
    """Return hub CPI YoY as a wide frame: month-start DatetimeIndex x ISO-3."""
    df = pd.read_parquet(HUB_CACHE)
    df = df[["Date", "Country", "CPI_yoy"]].dropna(subset=["CPI_yoy"])
    df["Date"] = (
        pd.to_datetime(df["Date"], utc=True)
        .dt.tz_localize(None)
        .dt.to_period("M")
        .dt.to_timestamp(how="start")
    )
    df["iso"] = df["Country"].map(NAME_TO_ISO)
    unmapped = sorted(df.loc[df["iso"].isna(), "Country"].unique())
    if unmapped:
        print(f"  [skip] hub countries with no ISO mapping: {unmapped}")
    df = df.dropna(subset=["iso"])
    wide = df.pivot_table(index="Date", columns="iso", values="CPI_yoy")
    return wide.sort_index()


def check_cache_age(max_age_days: int) -> None:
    if not HUB_STATE.exists():
        print(f"  [warn] no hub state file at {HUB_STATE} — cache age unknown")
        return
    with HUB_STATE.open(encoding="utf-8") as f:
        state = json.load(f)
    fetched_at = pd.to_datetime(state.get("fetched_at"))
    age = (datetime.datetime.now() - fetched_at).days
    print(f"  Hub cache fetched {fetched_at:%Y-%m-%d} ({age} day(s) ago), "
          f"data through {state.get('latest update', 'unknown')[:10]}")
    if age > max_age_days:
        print(f"  [warn] cache older than {max_age_days} days — refresh it from "
              f"{HUB_ROOT} with:  python report.py run --no-email --no-open")


def refresh(config_path: Path, dry_run: bool, max_age_days: int,
            hub_wins_months: int = 24) -> None:
    if not HUB_CACHE.exists():
        sys.exit(f"Hub cache not found: {HUB_CACHE}\n"
                 "Set DDE_HUB_ROOT (or --hub-root) to your DDE-Data-Hub checkout "
                 "and run its report once to populate the cache.")
    config = load_config(config_path)
    data_path = Path(config["paths"]["data"])
    sheet = config["paths"]["sheet"]
    date_col = config["paths"]["date_col"]
    countries = config["countries"]

    print(f"Refreshing {data_path} from DDE-Data-Hub cache")
    check_cache_age(max_age_days)

    hub = load_hub_cpi()
    file_df = (
        pd.read_excel(data_path, sheet_name=sheet, parse_dates=[date_col])
        .set_index(date_col)
        .sort_index()
    )

    # Extend forward to the hub's latest month; never prepend or drop rows.
    new_idx = pd.date_range(file_df.index.min(),
                            max(file_df.index.max(), hub.index.max()),
                            freq="MS")
    out = file_df.reindex(new_idx)
    out.index.name = date_col

    # Hub values take precedence only in this trailing window; before it the
    # file (CEPAL working-copy vintage) is authoritative and the hub only
    # fills gaps. See module docstring for the vintage-divergence rationale.
    recent = out.index >= hub.index.max() - pd.DateOffset(months=hub_wins_months)

    n_new_rows = len(out) - len(file_df)
    added, revised, missing = {}, [], []
    for iso in countries:
        if iso not in out.columns or iso not in hub.columns:
            missing.append(iso)
            continue
        hub_col = hub[iso].reindex(out.index)
        old_col = out[iso]

        merged = old_col.combine_first(hub_col)          # history: file wins
        merged[recent] = hub_col[recent].combine_first(old_col[recent])

        n_rev = int((merged - old_col).abs().gt(REVISION_TOL).sum())
        if n_rev:
            revised.append(f"{iso}({n_rev})")
        n_add = int((merged.notna() & old_col.isna()).sum())
        if n_add:
            added[iso] = n_add
        out[iso] = merged

    print(f"\n  New months appended to the sheet : {n_new_rows}")
    print(f"  Countries with new observations  : "
          f"{', '.join(f'{k}+{v}' for k, v in sorted(added.items())) or 'none'}")
    print(f"  Revised overlapping values >|{REVISION_TOL}|: "
          f"{', '.join(revised) or 'none'}")
    if missing:
        print(f"  [warn] no hub series for: {', '.join(missing)} — file values kept")

    stale = [iso for iso in countries
             if iso in hub.columns
             and hub[iso].dropna().index.max() < out[iso].dropna().index.max()]
    if stale:
        print(f"  [note] file is fresher than hub for: {', '.join(stale)}")

    if dry_run:
        print("\n  DRY RUN — no file written.")
        return

    backup_dir = data_path.parent / "backups"
    backup_dir.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = backup_dir / f"{data_path.stem}_{stamp}{data_path.suffix}"
    shutil.copy2(data_path, backup)
    print(f"\n  Backup written: {backup}")

    out.reset_index().to_excel(data_path, sheet_name=sheet, index=False)
    print(f"  Saved: {data_path}  "
          f"(rows {len(out)}, last month {out.index.max():%Y-%m})")


def _cli():
    parser = argparse.ArgumentParser(
        description="Refresh lac_cpi.xlsx country columns from the DDE-Data-Hub cache")
    parser.add_argument("--config", default=str(CONFIG_PATH), help="Path to cpi.yaml")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would change without writing")
    parser.add_argument("--max-age-days", type=int, default=35,
                        help="Warn if the hub cache is older than this (default 35)")
    parser.add_argument("--hub-root", default=None,
                        help="Path to the DDE-Data-Hub checkout (default: "
                             "DDE_HUB_ROOT env var, then C:/DS_ML/CEPAL/DDE-Data-Hub)")
    parser.add_argument("--hub-wins-months", type=int, default=24,
                        help="Trailing window (months) where hub values override "
                             "file values; earlier history keeps the file's "
                             "working-copy vintage (default 24)")
    args = parser.parse_args()
    if args.hub_root:
        global HUB_ROOT, HUB_CACHE, HUB_STATE
        HUB_ROOT = Path(args.hub_root)
        HUB_CACHE = HUB_ROOT / "data/cache/46004_LAC_5/46004_LAC_5.parquet"
        HUB_STATE = HUB_ROOT / "data/cache/46004_LAC_5/state/state_obj.json"
    refresh(Path(args.config), dry_run=args.dry_run, max_age_days=args.max_age_days,
            hub_wins_months=args.hub_wins_months)


if __name__ == "__main__":
    _cli()
