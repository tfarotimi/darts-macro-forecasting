"""
Pull country-specific exogenous variables from FRED and IMF IFS, apply per-
variable transforms, save raw + transformed to the file configured under
exog.exog_data_path.

Output sheets (matches load_country_exog in src/data.py):
    {country}_M, {country}_M_raw
    {country}_Q, {country}_Q_raw

Usage:
    pip install pandas-datareader requests
    python scripts/fetch_country_exog.py
"""
import time
import numpy as np
import pandas as pd
import requests
from pathlib import Path
from pandas_datareader import data as pdr

from src.data import load_config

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


# IMF IFS coverage for LAC — ISO-2 country codes for the SDMX endpoint
LAC_IFS_COUNTRIES = {
    "ARG": "AR", "BOL": "BO", "BRA": "BR", "CHL": "CL", "COL": "CO",
    "ECU": "EC", "PRY": "PY", "PER": "PE", "URY": "UY",
    "CRI": "CR", "SLV": "SV", "GTM": "GT", "HTI": "HT", "HND": "HN",
    "MEX": "MX", "NIC": "NI", "PAN": "PA", "DOM": "DO",
    "ATG": "AG", "BHS": "BS", "BRB": "BB", "BLZ": "BZ", "DMA": "DM",
    "GRD": "GD", "GUY": "GY", "TTO": "TT", "VEN": "VE",
    "JAM": "JM", "SUR": "SR", "KNA": "KN", "VCT": "VC", "LCA": "LC",
}

# IMF IFS series for country-specific macro context, monthly where possible.
# Schema: {ifs_id: {label, transform}}
IFS_MONTHLY = {
    "ENDA_XDC_USD_RATE": {"label": "FX_USD",       "transform": "log_diff"},
    "FPOLM_PA":          {"label": "POLICY_RATE",  "transform": "none"},
    "FILR_PA":           {"label": "LENDING_RATE", "transform": "none"},
    "FMB_USD":           {"label": "MONEY_BASE",   "transform": "log_diff"},
    "AIP_IX":            {"label": "IND_PROD",     "transform": "log_diff"},
}

IFS_BASE = "http://dataservices.imf.org/REST/SDMX_JSON.svc/CompactData/IFS"
IFS_SLEEP = 0.5   # be polite — IMF API rate-limits aggressively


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


def fetch_ifs_series(iso2: str, ifs_id: str) -> pd.Series | None:
    """Fetch one IMF IFS monthly series.  Returns None if unavailable."""
    url = f"{IFS_BASE}/M.{iso2}.{ifs_id}"
    try:
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        payload = r.json()
    except Exception as e:
        print(f"    [IFS] HTTP failed for {iso2}/{ifs_id}: {e}")
        return None

    series = payload.get("CompactData", {}).get("DataSet", {}).get("Series")
    if not series:
        return None
    obs = series.get("Obs", [])
    if not isinstance(obs, list):
        obs = [obs]

    rows = []
    for o in obs:
        d, v = o.get("@TIME_PERIOD"), o.get("@OBS_VALUE")
        if not (d and v):
            continue
        try:
            ts = pd.Period(d, freq="M").to_timestamp(how="start")
            rows.append((ts, float(v)))
        except Exception:
            continue
    if not rows:
        return None
    s = pd.DataFrame(rows, columns=["date", "value"]).set_index("date")["value"].sort_index()
    return s[s.index >= START]


def fetch_ifs_country(country_code: str, iso2: str) -> dict:
    """Pull all IFS series for one country.  Returns same shape as fetch_country()."""
    buckets = {("M", "raw"): {}, ("M", "trans"): {}}
    for ifs_id, cfg in IFS_MONTHLY.items():
        print(f"  IFS {ifs_id:<22} -> {cfg['label']:<14} [{cfg['transform']}]")
        s = fetch_ifs_series(iso2, ifs_id)
        time.sleep(IFS_SLEEP)
        if s is None or s.empty:
            print(f"    no data")
            continue
        raw = s.rename(cfg["label"])
        trans = transform_series(s, cfg["transform"]).dropna().rename(cfg["label"])
        buckets[("M", "raw")][cfg["label"]] = raw
        buckets[("M", "trans")][cfg["label"]] = trans

    out = {}
    for (freq, kind), series_dict in buckets.items():
        if not series_dict:
            continue
        df = pd.concat(series_dict.values(), axis=1).sort_index()
        df.index.name = "date"
        out[(freq, kind)] = df
    return out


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


def main():
    countries = sorted(set(LAC_IFS_COUNTRIES.keys()) | set(COUNTRY_VARIABLES.keys()))
    with pd.ExcelWriter(OUTPUT_PATH) as w:
        for country in countries:
            print(f"\n=== {country} ===")

            fred_data = {}
            if country in COUNTRY_VARIABLES and COUNTRY_VARIABLES[country]:
                print(f" FRED:")
                fred_data = fetch_country(country, COUNTRY_VARIABLES[country])

            ifs_data = {}
            if country in LAC_IFS_COUNTRIES:
                print(f" IMF IFS ({LAC_IFS_COUNTRIES[country]}):")
                ifs_data = fetch_ifs_country(country, LAC_IFS_COUNTRIES[country])

            combined = merge_sources(fred_data, ifs_data)
            if not combined:
                print(f"  no data for {country}")
                continue

            for (freq, kind), df in combined.items():
                suffix = "_raw" if kind == "raw" else ""
                sheet = f"{country}_{freq}{suffix}"
                df.reset_index().to_excel(w, sheet_name=sheet, index=False)
                print(f"  wrote {sheet}: {len(df.columns)} cols, {len(df)} rows")

    print(f"\noutput: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
