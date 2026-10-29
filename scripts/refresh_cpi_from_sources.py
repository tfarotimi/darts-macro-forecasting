"""
Refresh the 33 country columns of data/lac_cpi.xlsx (CPI inflation, YoY %) from
two sources:

  - DDE-Data-Hub's published CPI (PRE_IPC_M in data/curated/master_long.parquet)
    -> the trailing --hub-wins-months window (default 24) and every month newer
    than CEPALSTAT. The hub already ranks its own sources: the central bank's or
    statistics office's value where it downloads one (BRA, CHL, CRI, MEX, PER,
    SLV, ...), Alphacast 46004 for the rest. So the newest official print reaches
    the forecast as soon as the hub has it.
  - CEPALSTAT indicator 365 (CEPAL's published monthly CPI index, from 1981)
    -> HISTORY, and months the hub lacks. YoY is computed from the index after
    repairing known rebasing breaks (see KNOWN_REBASES).

Precedence per country-month:
    trailing window : hub  > CEPALSTAT > existing file value
    history         : CEPALSTAT > hub  > existing file value
The existing file value only survives where NEITHER source has the month; the
script reports how many such cells remain. (Replaces the old rule that kept
the CEPAL working copy's history; the working copy is no longer used.)

The hub table is rebuilt by the hub's ETL (python -m src.etl.run_etl), not by
this pipeline; a stale table is reported, and run_round.py stops on it.

Rebasing breaks: CEPALSTAT splices base changes into the index level, so a
rebase looks like a one-month jump (e.g. MEX 2010-01: -27.5%) and corrupts the
12 YoY values that span it. A genuine price shock looks identical in the data
(CUB 2021-01 currency unification: +36.5%), so breaks are NOT auto-corrected:
KNOWN_REBASES lists the verified ones (repaired by replacing that month's m/m
change with the mean of its neighbours, i.e. chain-linking); any other
January jump > 15% with calm neighbours is printed as a SUSPECT for review.

md_* / R0* / PMC_* columns are preserved verbatim (md_* is only used for the
report's md_check).

A timestamped backup of lac_cpi.xlsx is written to data/backups/ before any write.

Usage:
    python scripts/refresh_cpi_from_sources.py --dry-run
    python scripts/refresh_cpi_from_sources.py

If the hub table is stale (> --max-age-days), rebuild it first from the
DDE-Data-Hub repo:  python -m src.etl.run_etl --no-email --no-load
"""

import argparse
import datetime
import os
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.data import load_config  # noqa: E402

CONFIG_PATH = Path("configs/cpi.yaml")

# Location of the DDE-Data-Hub repo checkout. Override on other machines with
# the DDE_HUB_ROOT env var or the --hub-root CLI flag.
HUB_ROOT = Path(os.environ.get("DDE_HUB_ROOT", "C:/DS_ML/CEPAL/DDE-Data-Hub"))
HUB_MASTER = HUB_ROOT / "data/curated/master_long.parquet"
HUB_SERIES = "PRE_IPC_M"      # monthly CPI YoY %, official source first (hub workflows/data.py)
HUB_REBUILD = "python -m src.etl.run_etl --no-email --no-load"

CEPAL_URL = "https://api-cepalstat.cepal.org/cepalstat/api/v1/indicator/365"

# Verified rebasing breaks in the CEPALSTAT index (ISO -> first month of the new
# base). Each shows a single-month level jump with flat neighbours and a 12-month
# block of YoY errors vs the CEPAL working copy that disappears once repaired
# (checked 2026-10). Add new ones only after confirming them the same way.
KNOWN_REBASES = {
    "CHL": ["2010-01"],   # -27.7% m/m in the index
    "GTM": ["2010-01"],   # -55.5%
    "MEX": ["2010-01"],   # -27.5%
    "GUY": ["2010-01"],   # +18.5%
}
SUSPECT_JUMP = 15.0       # |m/m log change, %| in a January that is flagged for review

# Source country names -> ISO-3 codes used in lac_cpi.xlsx.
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

# Threshold for reporting a changed value as a revision (sources carry 2 dp or
# more; below 0.01 is rounding noise).
REVISION_TOL = 0.01
MONTHS = {n: i for i, n in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], 1)}


# ------------------------------------------------------------------ hub

def load_hub_cpi():
    """Hub CPI YoY as two wide frames (month-start DatetimeIndex x ISO-3): the
    values, and each value's source_class ("Oficial" = central bank or statistics
    office, "Alphacast", ...)."""
    df = pd.read_parquet(HUB_MASTER, columns=["Code", "indicator_code", "Date", "Value", "source_class"])
    df = df[df["indicator_code"] == HUB_SERIES].dropna(subset=["Value"])
    df["Date"] = pd.to_datetime(df["Date"]).dt.to_period("M").dt.to_timestamp(how="start")
    df = df.drop_duplicates(["Code", "Date"], keep="first")
    values = df.pivot(index="Date", columns="Code", values="Value").sort_index()
    sources = df.pivot(index="Date", columns="Code", values="source_class").reindex(values.index)
    return values, sources


def hub_age_days() -> float:
    """Days since the hub's master table was last written (its ETL run)."""
    return (datetime.datetime.now()
            - datetime.datetime.fromtimestamp(HUB_MASTER.stat().st_mtime)).total_seconds() / 86400


def check_hub_age(max_age_days: int) -> None:
    age = hub_age_days()
    written = datetime.datetime.fromtimestamp(HUB_MASTER.stat().st_mtime)
    print(f"  Hub table written {written:%Y-%m-%d %H:%M} ({age:.0f} day(s) ago)")
    if age > max_age_days:
        print(f"  [warn] hub table older than {max_age_days} days — rebuild it in {HUB_ROOT} with:  "
              f"{HUB_REBUILD}")


def describe_hub_latest(hub: pd.DataFrame, src: pd.DataFrame, countries) -> None:
    """One line per newest month: which countries the hub has it for, and from which source."""
    last = {c: hub[c].last_valid_index() for c in countries if c in hub.columns}
    for month in sorted({m for m in last.values() if m is not None}, reverse=True)[:3]:
        cs = sorted(c for c, m in last.items() if m == month)
        tags = [f"{c}{'*' if src.at[month, c] == 'Oficial' else ''}" for c in cs]
        print(f"    {month:%Y-%m}: {', '.join(tags)}")
    print("    (* = central bank or statistics office)")


# ------------------------------------------------------------- CEPALSTAT

def fetch_cepalstat_index() -> pd.DataFrame:
    """CPI index levels: month-start DatetimeIndex x ISO-3."""
    params = {"lang": "en", "format": "json"}
    dims = requests.get(f"{CEPAL_URL}/dimensions", params=params, timeout=120).json()
    data = requests.get(f"{CEPAL_URL}/data", params=params, timeout=300).json()
    names = {m["id"]: m["name"] for d in dims["body"]["dimensions"] for m in d["members"]}
    rows = []
    for r in data["body"]["data"]:
        if r.get("value") is None:
            continue
        iso = r.get("iso3") or NAME_TO_ISO.get(names.get(r.get("dim_208"), ""))
        year, month = names.get(r.get("dim_29117")), MONTHS.get(names.get(r.get("dim_515")))
        if iso and month and str(year).isdigit():
            rows.append((iso, pd.Timestamp(int(year), month, 1), float(r["value"])))
    df = pd.DataFrame(rows, columns=["iso", "date", "v"])
    return df.pivot_table(index="date", columns="iso", values="v", aggfunc="first").sort_index()


def repair_rebases(levels: pd.DataFrame, rebases: dict) -> pd.DataFrame:
    """Chain-link each listed rebase: replace that month's m/m log change with
    the mean of the neighbouring months' changes and rebuild the level."""
    out = levels.copy()
    for iso, months in rebases.items():
        if iso not in out.columns:
            continue
        s = out[iso].dropna()
        lg = np.log(s)
        d = lg.diff()
        for m in months:
            t = pd.Timestamp(m)
            if t not in d.index:
                continue
            i = d.index.get_loc(t)
            neigh = [d.iloc[j] for j in (i - 1, i + 1) if 0 < j < len(d) and not np.isnan(d.iloc[j])]
            d.iloc[i] = float(np.mean(neigh)) if neigh else 0.0
        rebuilt = lg.iloc[0] + d.fillna(0).cumsum()
        out[iso] = np.exp(rebuilt).reindex(out.index)
    return out


def suspect_jumps(levels: pd.DataFrame, rebases: dict, since="2000-01-01") -> list:
    """January m/m jumps > SUSPECT_JUMP with calm neighbours, not already listed."""
    found = []
    mom = np.log(levels).diff() * 100
    for iso in mom.columns:
        s = mom[iso].dropna()
        s = s[s.index >= since]
        neigh = s.rolling(13, center=True, min_periods=5).median()
        for t in s.index[(s.index.month == 1) & (s.abs() > SUSPECT_JUMP)]:
            if not np.isnan(neigh.get(t, np.nan)) and abs(neigh[t]) < 3 \
                    and t.strftime("%Y-%m") not in rebases.get(iso, []):
                found.append(f"{iso} {t:%Y-%m} ({s[t]:+.1f}% m/m)")
    return found


def cepalstat_yoy(rebases=KNOWN_REBASES):
    levels = fetch_cepalstat_index()
    repaired = repair_rebases(levels, rebases)
    yoy = repaired.pct_change(12, fill_method=None) * 100
    return yoy, suspect_jumps(levels, rebases)


# --------------------------------------------------------------- refresh

def refresh(config_path: Path, dry_run: bool, max_age_days: int,
            hub_wins_months: int = 24) -> None:
    if not HUB_MASTER.exists() or HUB_MASTER.stat().st_size == 0:
        sys.exit(f"Hub table not found or empty: {HUB_MASTER}\n"
                 "Set DDE_HUB_ROOT (or --hub-root) to your DDE-Data-Hub checkout "
                 f"and run its ETL once:  {HUB_REBUILD}")
    config = load_config(config_path)
    data_path = Path(config["paths"]["data"])
    sheet = config["paths"]["sheet"]
    date_col = config["paths"]["date_col"]
    countries = config["countries"]

    print(f"Refreshing {data_path} from DDE-Data-Hub ({HUB_SERIES}) + CEPALSTAT")
    check_hub_age(max_age_days)
    hub, hub_src = load_hub_cpi()
    print(f"  Hub: {hub.shape[1]} countries; newest months:")
    describe_hub_latest(hub, hub_src, countries)
    print("  Fetching CEPALSTAT indicator 365 (CPI index) ...")
    try:
        cep, suspects = cepalstat_yoy()
    except Exception as e:
        sys.exit(f"CEPALSTAT request failed: {e}")
    print(f"  CEPALSTAT: {cep.shape[1]} countries, through {cep.dropna(how='all').index.max():%Y-%m}; "
          f"rebases repaired: {', '.join(f'{k} {v[0]}' for k, v in KNOWN_REBASES.items())}")
    if suspects:
        print(f"  [review] unlisted January jumps (genuine shock or new rebase?): {'; '.join(suspects)}")

    file_df = (
        pd.read_excel(data_path, sheet_name=sheet, parse_dates=[date_col])
        .set_index(date_col)
        .sort_index()
    )
    # Extend forward to the newest month either source has; never prepend or drop rows.
    latest = max(file_df.index.max(), hub.index.max(), cep.dropna(how="all").index.max())
    new_idx = pd.date_range(file_df.index.min(), latest, freq="MS")
    out = file_df.reindex(new_idx)
    out.index.name = date_col
    recent = out.index >= latest - pd.DateOffset(months=hub_wins_months)

    n_new_rows = len(out) - len(file_df)
    added, revised, missing, file_only = {}, [], [], {}
    for iso in countries:
        if iso not in out.columns:
            missing.append(iso)
            continue
        old = out[iso]
        h = hub[iso].reindex(out.index) if iso in hub.columns else pd.Series(np.nan, index=out.index)
        c = cep[iso].reindex(out.index) if iso in cep.columns else pd.Series(np.nan, index=out.index)
        if h.isna().all() and c.isna().all():
            missing.append(iso)
            continue
        merged = c.combine_first(h).combine_first(old)                       # history
        merged[recent] = h[recent].combine_first(c[recent]).combine_first(old[recent])

        n_rev = int((merged - old).abs().gt(REVISION_TOL).sum())
        if n_rev:
            revised.append(f"{iso}({n_rev})")
        n_add = int((merged.notna() & old.isna()).sum())
        if n_add:
            added[iso] = n_add
        n_fo = int((old.notna() & h.isna() & c.isna()).sum())
        if n_fo:
            file_only[iso] = n_fo
        out[iso] = merged

    print(f"\n  New months appended to the sheet : {n_new_rows}")
    print(f"  Countries with new observations  : "
          f"{', '.join(f'{k}+{v}' for k, v in sorted(added.items())) or 'none'}")
    print(f"  Changed values >|{REVISION_TOL}| (revisions / new source): {', '.join(revised) or 'none'}")
    print(f"  Cells kept from the old file (no source has them): "
          f"{', '.join(f'{k}:{v}' for k, v in sorted(file_only.items())) or 'none'}")
    if missing:
        print(f"  [warn] no source series for: {', '.join(missing)} — file values kept")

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
        description="Refresh lac_cpi.xlsx country columns from the DDE-Data-Hub CPI table "
                    "(recent months, official sources first) and CEPALSTAT (history)")
    parser.add_argument("--config", default=str(CONFIG_PATH), help="Path to cpi.yaml")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would change without writing")
    parser.add_argument("--max-age-days", type=int, default=35,
                        help="Warn if the hub table is older than this (default 35)")
    parser.add_argument("--hub-root", default=None,
                        help="Path to the DDE-Data-Hub checkout (default: "
                             "DDE_HUB_ROOT env var, then C:/DS_ML/CEPAL/DDE-Data-Hub)")
    parser.add_argument("--hub-wins-months", type=int, default=24,
                        help="Trailing window (months) where hub values take precedence "
                             "over CEPALSTAT (default 24)")
    args = parser.parse_args()
    if args.hub_root:
        global HUB_ROOT, HUB_MASTER
        HUB_ROOT = Path(args.hub_root)
        HUB_MASTER = HUB_ROOT / "data/curated/master_long.parquet"
    refresh(Path(args.config), dry_run=args.dry_run, max_age_days=args.max_age_days,
            hub_wins_months=args.hub_wins_months)


if __name__ == "__main__":
    _cli()
