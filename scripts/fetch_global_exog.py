"""
Pull global exogenous variables from FRED (no API key required) and the NY Fed
(GSCPI), apply per-variable transforms, save raw + transformed to the file
configured under exog.exog_data_path.

Output sheets:
    global_M, global_M_raw   — monthly variables
    global_Q, global_Q_raw   — quarterly variables

The sheets are MERGED into the workbook (scripts/_exog_io.py): fetched columns
replace same-named columns, every other column and sheet (the hand-curated
{ISO}_* sheets) is preserved, and a timestamped backup is written first.

Usage:
    python scripts/fetch_global_exog.py [--dry-run]
"""
import argparse
import io
import sys
import numpy as np
import pandas as pd
import requests
from pathlib import Path
from pandas_datareader import data as pdr

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.data import load_config  # noqa: E402
from scripts._exog_io import merge_into_workbook, failures_to_flag  # noqa: E402


CONFIG_PATH = Path("configs/gdp.yaml")

config = load_config(CONFIG_PATH)

OUTPUT_PATH = config["exog"]["exog_data_path"]
START = "1990-01-01"

# fred_id : {source_freq, transform, label}
#   source_freq: "M" monthly, "D" daily (-> monthly mean), "Q" quarterly
#   transform:   "none" | "log_diff" | "diff"
VARIABLES = {
    # Monthly
    "FEDFUNDS":      {"freq": "M", "transform": "none",     "label": "FEDFUNDS"},
    "POILBREUSDM":   {"freq": "M", "transform": "log_diff", "label": "POILBREUSDM"},
    "PFOODINDEXM":   {"freq": "M", "transform": "log_diff", "label": "PFOODINDEXM"},
    "PALLFNFINDEXM": {"freq": "M", "transform": "log_diff", "label": "METALS"},
    "PCOPPUSDM":     {"freq": "M", "transform": "log_diff", "label": "COPPER"},
    "CPIAUCSL":      {"freq": "M", "transform": "log_diff", "label": "US_CPI"},
    # Daily -> monthly mean
    "VIXCLS":        {"freq": "D", "transform": "none",     "label": "VIX"},
    "DGS10":         {"freq": "D", "transform": "diff",     "label": "UST10Y"},
    "DTWEXBGS":      {"freq": "D", "transform": "log_diff", "label": "DXY"},
    "T10Y2Y":        {"freq": "D", "transform": "none",     "label": "YIELD_CURVE"},
    # Quarterly
    "GDPC1":         {"freq": "Q", "transform": "log_diff", "label": "US_GDP"},
}

# Sources outside FRED — each builds a monthly pd.Series labelled by the dict key.
EXTERNAL = {
    "GSCPI": {
        "url": "https://www.newyorkfed.org/medialibrary/research/policy/gscpi/data/gscpi_data.xlsx",
        "transform": "none",
    },
}


def transform_series(s: pd.Series, kind: str) -> pd.Series:
    if kind == "none":
        return s
    if kind == "log_diff":
        return np.log(s).diff() * 100
    if kind == "diff":
        return s.diff()
    raise ValueError(f"unknown transform: {kind}")


def fetch_one(sid: str, cfg: dict) -> tuple[pd.Series, pd.Series, str]:
    df = pdr.DataReader(sid, "fred", start=START)
    s = df[sid].dropna()
    s.index = pd.to_datetime(s.index)

    if cfg["freq"] == "D":
        s = s.resample("MS").mean()
        out_freq = "M"
    elif cfg["freq"] == "M":
        s.index = s.index.to_period("M").to_timestamp(how="start")
        out_freq = "M"
    elif cfg["freq"] == "Q":
        s.index = s.index.to_period("Q").to_timestamp(how="end").normalize()
        out_freq = "Q"
    else:
        raise ValueError(f"unknown freq: {cfg['freq']}")

    raw = s.copy().rename(cfg["label"])
    trans = transform_series(s, cfg["transform"]).dropna().rename(cfg["label"])
    return raw, trans, out_freq


def fetch_gscpi(url: str) -> pd.Series:
    """NY Fed Global Supply Chain Pressure Index — monthly, single sheet."""
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    df = pd.read_excel(io.BytesIO(r.content), sheet_name=0)
    # The NY Fed sheet has 'Date' and 'GSCPI' (or similar) columns; pick first
    # numeric column and parse the date column robustly.
    date_col = next(c for c in df.columns if "date" in str(c).lower())
    val_col  = next(c for c in df.columns if c != date_col and pd.api.types.is_numeric_dtype(df[c]))
    s = df[[date_col, val_col]].dropna()
    s[date_col] = pd.to_datetime(s[date_col])
    s = s.set_index(date_col)[val_col].sort_index()
    s.index = s.index.to_period("M").to_timestamp(how="start")
    return s.rename("GSCPI")


def main(dry_run: bool = False, existing_only: bool = False):
    buckets = {"M": {"raw": {}, "trans": {}}, "Q": {"raw": {}, "trans": {}}}
    failed = []

    for sid, cfg in VARIABLES.items():
        print(f"fetching {sid:<14} -> {cfg['label']:<14} [{cfg['freq']}/{cfg['transform']}]")
        try:
            raw, trans, freq = fetch_one(sid, cfg)
            buckets[freq]["raw"][cfg["label"]] = raw
            buckets[freq]["trans"][cfg["label"]] = trans
        except Exception as e:
            print(f"  failed: {e}")
            failed.append(cfg["label"])

    # GSCPI — NY Fed, monthly, no transform (it's already an index)
    for label, ext in EXTERNAL.items():
        print(f"fetching {label:<14} -> {label:<14} [external/{ext['transform']}]")
        try:
            raw = fetch_gscpi(ext["url"])
            trans = transform_series(raw, ext["transform"]).dropna().rename(label)
            buckets["M"]["raw"][label] = raw.rename(label)
            buckets["M"]["trans"][label] = trans
        except Exception as e:
            print(f"  failed: {e}")
            failed.append(label)

    sheets = {}
    for freq in ("M", "Q"):
        if not buckets[freq]["trans"]:
            continue
        trans_df = pd.concat(buckets[freq]["trans"].values(), axis=1).sort_index()
        raw_df = pd.concat(buckets[freq]["raw"].values(), axis=1).sort_index()
        trans_df.index.name = "date"
        raw_df.index.name = "date"
        sheets[f"global_{freq}"] = trans_df
        sheets[f"global_{freq}_raw"] = raw_df

    flag = failures_to_flag(OUTPUT_PATH, failed, existing_only)
    if sheets:
        print(f"\nMerging into {OUTPUT_PATH}:")
        merge_into_workbook(OUTPUT_PATH, sheets, date_col=config["exog"]["date_col"],
                            dry_run=dry_run, existing_only=existing_only)
    else:
        print("\nNothing fetched — workbook left untouched.")
    if flag:
        # Exit code 2 = warning: run_round shows WARN instead of OK. These
        # covariates keep their old values and are projected from their last month.
        print(f"\n[warn] not refreshed (pipeline covariates): {', '.join(flag)}")
        sys.exit(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Fetch global covariates and merge them into the exog workbook")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch and report column changes without writing")
    parser.add_argument("--existing-only", action="store_true",
                        help="Only refresh columns already in the workbook; never add "
                             "sheets or columns (routine refresh, no new covariates)")
    args = parser.parse_args()
    main(dry_run=args.dry_run, existing_only=args.existing_only)
