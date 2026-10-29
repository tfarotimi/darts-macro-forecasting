"""
Pull country-specific exogenous variables from FRED and the IMF SDMX API, apply
per-variable transforms, save raw + transformed to the file configured under
exog.exog_data_path.

Output sheets (matches load_country_exog in src/data.py):
    {country}_M, {country}_M_raw
    {country}_Q, {country}_Q_raw

The sheets are MERGED into the workbook (scripts/_exog_io.py): fetched columns
replace same-named columns, every other column and sheet (er_yoy, cpi_exp, the
hand-curated {ISO}_Q gap sheets, global_*) is preserved, and a timestamped
backup is written first.

Usage:
    python scripts/fetch_country_exog.py [--dry-run]
"""
import argparse
import sys
import time
import xml.etree.ElementTree as ET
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


# country : { fred_id : {freq, transform, label} }
# FRED is used for high-quality series that map cleanly to FRED IDs.
COUNTRY_VARIABLES = {
    "BRA": {
        "DEXBZUS":     {"freq": "D", "transform": "log_diff", "label": "BRL_USD"},
        "PIORECRUSDM": {"freq": "M", "transform": "log_diff", "label": "IRON_ORE"},
    },
    "MEX": {
        "DEXMXUS":     {"freq": "D", "transform": "log_diff", "label": "MXN_USD"},
    },
    "CHL": {
        "PCOPPUSDM":   {"freq": "M", "transform": "log_diff", "label": "COPPER"},
    },
}


# LAC countries to pull from the IMF. The new IMF SDMX API keys countries by
# ISO-3 directly (the retired IFS API used ISO-2).
LAC_IMF_COUNTRIES = [
    "ARG", "BOL", "BRA", "CHL", "COL", "ECU", "PRY", "PER", "URY",
    "CRI", "SLV", "GTM", "HTI", "HND", "MEX", "NIC", "PAN", "DOM",
    "ATG", "BHS", "BRB", "BLZ", "DMA", "GRD", "GUY", "TTO", "VEN",
    "JAM", "SUR", "KNA", "VCT", "LCA",
]

# IMF series for country-specific macro context, monthly. The legacy IFS API
# (dataservices.imf.org) was retired; IFS content now lives in topic dataflows
# on api.imf.org. Each entry maps the old IFS concept to its new dataflow and
# series key ({c} = '+'-joined ISO-3 list, so one request covers all countries).
#   label: {dataflow, key, transform, old IFS id}
IMF_MONTHLY = {
    "FX_USD":       {"dataflow": "ER",      "key": "{c}.XDC_USD.PA_RT.M",
                     "transform": "log_diff"},   # was ENDA_XDC_USD_RATE (period avg)
    "POLICY_RATE":  {"dataflow": "MFS_IR",  "key": "{c}.MFS166_RT_PT_A_PT.M",
                     "transform": "none"},       # was FPOLM_PA
    "LENDING_RATE": {"dataflow": "MFS_IR",  "key": "{c}.MFS162_RT_PT_A_PT.M",
                     "transform": "none"},       # was FILR_PA
    "MONEY_BASE":   {"dataflow": "MFS_CBS", "key": "{c}.S121_L_MB_CBS.XDC.M",
                     "transform": "log_diff"},   # was FMB_USD; now domestic currency
    "IND_PROD":     {"dataflow": "PI",      "key": "{c}.IND.IX.M",
                     "transform": "log_diff"},   # was AIP_IX
}

IMF_BASE = "https://api.imf.org/external/sdmx/2.1/data/IMF.STA,{dataflow}/{key}"
IMF_SLEEP = 0.5   # be polite — IMF API rate-limits aggressively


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


def fetch_imf_series(label: str, cfg: dict, countries: list) -> dict:
    """Fetch one IMF monthly series for all `countries` in a single request.
    Returns {iso3: pd.Series}; countries the IMF has no data for are absent."""
    url = IMF_BASE.format(dataflow=cfg["dataflow"],
                          key=cfg["key"].format(c="+".join(countries)))
    try:
        r = requests.get(url, params={"startPeriod": START[:7]},
                         headers={"Accept": "application/xml"}, timeout=120)
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception as e:
        print(f"    [IMF] request failed for {label} ({cfg['dataflow']}): {e}")
        return {}

    out = {}
    # StructureSpecificData: <Series COUNTRY=.. ...><Obs TIME_PERIOD="2025-M06" OBS_VALUE=".."/>
    for series in root.iter():
        if not series.tag.endswith("Series"):
            continue
        iso = series.get("COUNTRY")
        rows = []
        for o in series:
            d, v = o.get("TIME_PERIOD"), o.get("OBS_VALUE")
            if not (d and v):
                continue
            try:
                ts = pd.Period(d.replace("-M", "-"), freq="M").to_timestamp(how="start")
                rows.append((ts, float(v)))
            except Exception:
                continue
        if iso and rows:
            s = (pd.DataFrame(rows, columns=["date", "value"])
                   .set_index("date")["value"].sort_index())
            out[iso] = s[s.index >= START]
    return out


def fetch_imf_all(countries: list) -> dict:
    """Pull every IMF_MONTHLY series for all countries. Returns
    {iso3: {(freq, kind): DataFrame}} — same per-country shape as fetch_country()."""
    per_label = {}
    for label, cfg in IMF_MONTHLY.items():
        print(f"IMF {cfg['dataflow']:<8} {cfg['key'].format(c='*'):<26} -> {label:<14} "
              f"[{cfg['transform']}]")
        per_label[label] = fetch_imf_series(label, cfg, countries)
        print(f"    {len(per_label[label])} countries with data")
        time.sleep(IMF_SLEEP)

    result = {}
    for country in countries:
        buckets = {("M", "raw"): {}, ("M", "trans"): {}}
        for label, cfg in IMF_MONTHLY.items():
            s = per_label[label].get(country)
            if s is None or s.empty:
                continue
            buckets[("M", "raw")][label] = s.rename(label)
            buckets[("M", "trans")][label] = (
                transform_series(s, cfg["transform"]).dropna().rename(label))
        out = {}
        for (freq, kind), series_dict in buckets.items():
            if not series_dict:
                continue
            df = pd.concat(series_dict.values(), axis=1).sort_index()
            df.index.name = "date"
            out[(freq, kind)] = df
        result[country] = out
    return result


FAILED = []   # labels whose fetch raised, for the end-of-run warning


def fetch_country(country: str, variables: dict) -> dict:
    """Returns {('M'|'Q', 'raw'|'trans'): DataFrame}."""
    buckets = {("M", "raw"): {}, ("M", "trans"): {},
               ("Q", "raw"): {}, ("Q", "trans"): {}}

    for sid, cfg in variables.items():
        print(f"  {sid:<14} -> {cfg['label']:<14} [{cfg['freq']}/{cfg['transform']}]")
        try:
            raw, trans, freq = fetch_one(sid, cfg)
            buckets[(freq, "raw")][cfg["label"]] = raw
            buckets[(freq, "trans")][cfg["label"]] = trans
        except Exception as e:
            print(f"    failed: {e}")
            FAILED.append(cfg["label"])

    out = {}
    for (freq, kind), series_dict in buckets.items():
        if not series_dict:
            continue
        df = pd.concat(series_dict.values(), axis=1).sort_index()
        df.index.name = "date"
        out[(freq, kind)] = df
    return out


def merge_sources(*source_dicts):
    """Combine multiple {(freq, kind): df} dicts column-wise by index."""
    merged = {}
    keys = set().union(*[d.keys() for d in source_dicts])
    for key in keys:
        frames = [d[key] for d in source_dicts if key in d]
        if not frames:
            continue
        # Concat on columns, aligning by date
        combined = pd.concat(frames, axis=1)
        # Drop any duplicate column names that may arise (FRED + IFS overlap)
        combined = combined.loc[:, ~combined.columns.duplicated()]
        merged[key] = combined
    return merged


def main(dry_run: bool = False, existing_only: bool = False):
    countries = sorted(set(LAC_IMF_COUNTRIES) | set(COUNTRY_VARIABLES.keys()))
    imf_data = fetch_imf_all(LAC_IMF_COUNTRIES)

    sheets = {}
    for country in countries:
        print(f"\n=== {country} ===")

        fred_data = {}
        if country in COUNTRY_VARIABLES and COUNTRY_VARIABLES[country]:
            print(f" FRED:")
            fred_data = fetch_country(country, COUNTRY_VARIABLES[country])

        combined = merge_sources(fred_data, imf_data.get(country, {}))
        if not combined:
            print(f"  no data for {country}")
            continue

        for (freq, kind), df in combined.items():
            suffix = "_raw" if kind == "raw" else ""
            sheet = f"{country}_{freq}{suffix}"
            sheets[sheet] = df
            print(f"  fetched {sheet}: {len(df.columns)} cols, {len(df)} rows")

    flag = failures_to_flag(OUTPUT_PATH, FAILED, existing_only)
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
        description="Fetch country covariates and merge them into the exog workbook")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch and report column changes without writing")
    parser.add_argument("--existing-only", action="store_true",
                        help="Only refresh columns already in the workbook; never add "
                             "sheets or columns (routine refresh, no new covariates)")
    args = parser.parse_args()
    main(dry_run=args.dry_run, existing_only=args.existing_only)
