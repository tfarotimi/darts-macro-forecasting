"""
Rebuild data/lac_gdp.xlsx (quarterly real GDP, one column per country) from
public sources instead of manual updates.

Sources, per country, freshest first (ties broken in this order):
  1. IMF QNEA (api.imf.org)  B1GQ, chain-linked volume, seasonally adjusted
  2. IMF QNEA                same, not seasonally adjusted  -> STL-adjusted here
  3. CEPALSTAT indicator 286 GDP at constant prices (by base year, chain-linked
                             across base years)             -> STL-adjusted here
An IMF series labelled SA that still shows strong quarterly seasonality (e.g.
DOM) is treated as NSA.

Every output series is SEASONALLY ADJUSTED. The previous manual file mixed
treatments (GTM, JAM, NIC were NSA), which the non-seasonal models in the suite
fit badly.

Assembly per country:
  - log level from the chosen source (STL seasonal component removed if NSA)
  - quarters before the source starts are back-filled from the existing file's
    growth rates (STL-adjusted first if the file column is NSA)
  - rescaled to the file's level at the latest common quarter, so magnitudes
    stay comparable (the model works in log-differences; scale is irrelevant)
  - safety checks, per source: no implausible YoY jumps outside 2020-21 (a
    units / base-year break), and YoY growth correlating >= --min-corr with the
    file over their pre-2020 overlap. A failing source falls through to the
    next one; if none pass, the country is left unchanged and flagged

A timestamped backup is written to data/backups/ before any write.

Usage:
    python scripts/refresh_gdp_from_sources.py --dry-run
    python scripts/refresh_gdp_from_sources.py
"""
import argparse
import datetime
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from statsmodels.tsa.seasonal import STL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.data import load_config  # noqa: E402
from scripts.refresh_cpi_from_sources import NAME_TO_ISO  # noqa: E402

CONFIG_PATH = Path("configs/gdp.yaml")
IMF_URL = ("https://api.imf.org/external/sdmx/2.1/data/IMF.STA,QNEA/"
           "{countries}.B1GQ.Q.{sa}.XDC.Q")
CEPAL_URL = "https://api-cepalstat.cepal.org/cepalstat/api/v1/indicator/286"
CEPAL_GDP_MEMBER = 21046          # expenditure dimension: Gross domestic product (GDP)
SEASONALITY_NSA = 0.3             # share of q/q variance explained by quarter dummies
MAX_ABS_YOY = 40.0              # pp; |YoY| above this outside 2020-21 = series break
START = "1990"


def seasonality(log_level: pd.Series) -> float:
    d = log_level.diff().dropna()
    d = d[d.index.year < 2020]               # keep the COVID quarters out of it
    if len(d) < 12:
        return np.nan
    q = d.groupby(d.index.quarter).transform("mean")
    tot = ((d - d.mean()) ** 2).sum()
    return float(1 - ((d - q) ** 2).sum() / tot) if tot > 0 else np.nan


def stl_adjust(log_level: pd.Series) -> pd.Series:
    s = log_level.dropna()
    res = STL(s, period=4, robust=True).fit()
    return s - res.seasonal


def _qe(year: int, quarter: int) -> pd.Timestamp:
    return pd.Period(year=year, quarter=quarter, freq="Q").to_timestamp(how="end").normalize()


# ----------------------------------------------------------------- sources

def fetch_imf(countries: list, sa: str) -> dict:
    url = IMF_URL.format(countries="+".join(countries), sa=sa)
    try:
        r = requests.get(url, params={"startPeriod": f"{START}-Q1"},
                         headers={"Accept": "application/xml"}, timeout=180)
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception as e:
        print(f"  [IMF {sa}] request failed: {e}")
        return {}
    out = {}
    for s in root.iter():
        if not s.tag.endswith("Series"):
            continue
        rows = []
        for o in s:
            d, v = o.get("TIME_PERIOD"), o.get("OBS_VALUE")
            if d and v:
                y, q = d.split("-Q")
                rows.append((_qe(int(y), int(q)), float(v)))
        if rows:
            out[s.get("COUNTRY")] = pd.Series(dict(rows)).sort_index()
    return out


def fetch_cepalstat() -> dict:
    """{iso3: level Series}, chain-linking base-year vintages backwards by growth."""
    try:
        dims = requests.get(f"{CEPAL_URL}/dimensions", params={"lang": "en", "format": "json"},
                            timeout=120).json()["body"]["dimensions"]
        data = requests.get(f"{CEPAL_URL}/data", params={"members": CEPAL_GDP_MEMBER,
                            "lang": "en", "format": "json"}, timeout=180).json()["body"]["data"]
    except Exception as e:
        print(f"  [CEPALSTAT] request failed: {e}")
        return {}
    names = {m["id"]: m["name"] for d in dims for m in d["members"]}
    by_vintage = {}
    for r in data:
        if r.get("value") is None or r.get("dim_21005") != CEPAL_GDP_MEMBER:
            continue
        # Some rows (e.g. Jamaica) carry no iso3; fall back to the country name.
        iso = r.get("iso3") or NAME_TO_ISO.get(
            str(names.get(r.get("dim_20176"), "")).split("[")[0].strip())
        if not iso:
            continue
        year, qname = names.get(r.get("dim_29117")), names.get(r.get("dim_510"))
        if not (year and qname and str(year).isdigit()):
            continue
        key = (iso, r["dim_20176"])
        by_vintage.setdefault(key, {})[_qe(int(year), int(qname[-1]))] = float(r["value"])

    out = {}
    for iso in sorted({k[0] for k in by_vintage}):
        vint = sorted((pd.Series(v).sort_index() for (i, _), v in by_vintage.items() if i == iso),
                      key=lambda s: s.index.max(), reverse=True)
        log = np.log(vint[0])
        for older in vint[1:]:              # extend backwards using older vintages' growth
            g = np.log(older).diff()
            first = log.index.min()
            for t in sorted(g.index[g.index < first], reverse=True):
                nxt = log.index.min()
                if pd.isna(g.get(nxt)):
                    break
                log.loc[t] = log.loc[nxt] - g.loc[nxt]
                log = log.sort_index()
        out[iso] = np.exp(log.sort_index())
    return out


# ---------------------------------------------------------------- assembly

def candidates(iso, imf_sa, imf_nsa, cepal):
    """All usable sources for `iso` as (name, SA log level, raw log level),
    freshest first; ties keep the priority order IMF SA > IMF NSA > CEPALSTAT."""
    cands = []
    if iso in imf_sa:
        lg = np.log(imf_sa[iso])
        if seasonality(lg) > SEASONALITY_NSA:          # mislabelled SA (e.g. DOM)
            cands.append(("IMF QNEA SA-label (seasonal) + STL", stl_adjust(lg), lg))
        else:
            cands.append(("IMF QNEA SA", lg, lg))
    if iso in imf_nsa:
        lg = np.log(imf_nsa[iso])
        cands.append(("IMF QNEA NSA + STL", stl_adjust(lg), lg))
    if iso in cepal:
        lg = np.log(cepal[iso])
        cands.append(("CEPALSTAT + STL", stl_adjust(lg), lg))
    return sorted(cands, key=lambda c: c[1].index.max(), reverse=True)   # stable sort


def _yoy(log_level):
    return log_level.diff(4) * 100


def check_source(file_log_raw: pd.Series, src_raw_log: pd.Series, min_corr: float):
    """Reject a source if (a) its own YoY growth jumps implausibly outside the
    COVID years (a units or base-year break inside the series), or (b) its YoY
    growth disagrees with the existing file over their pre-2020 overlap. YoY is
    used rather than q/q because it is insensitive to seasonal-adjustment method
    (and to SA vs NSA), so it tests the data, not the filter."""
    y = _yoy(src_raw_log).dropna()
    y = y[(y.index.year < 2020) | (y.index.year > 2021)]
    if len(y) and y.abs().max() > MAX_ABS_YOY:
        return f"series break: |YoY| up to {y.abs().max():.0f}pp outside 2020-21"
    both = pd.concat([_yoy(file_log_raw), _yoy(src_raw_log)], axis=1).dropna()
    both = both[both.index.year < 2020]
    if len(both) >= 8:
        corr = float(both.corr().iloc[0, 1])
        if corr < min_corr:
            return f"YoY corr {corr:.2f} < {min_corr} vs file over {len(both)}q"
    return None


def assemble(file_level: pd.Series, src_log: pd.Series, src_raw_log: pd.Series):
    """Return (new level Series, info dict)."""
    info = {}
    f = file_level.dropna()
    f_log = np.log(f)
    both = pd.concat([_yoy(f_log), _yoy(src_raw_log)], axis=1).dropna()
    both = both[both.index.year < 2020]
    info["overlap_q"] = len(both)
    info["corr"] = float(both.corr().iloc[0, 1]) if len(both) >= 8 else np.nan
    if len(f_log) >= 12 and seasonality(f_log) > SEASONALITY_NSA:
        f_log = stl_adjust(f_log)
        info["file_was_nsa"] = True

    log = src_log.copy()
    # Back-fill quarters before the source starts from the file's growth.
    g = f_log.diff()
    for t in sorted(f_log.index[f_log.index < log.index.min()], reverse=True):
        nxt = log.index.min()
        if pd.isna(g.get(nxt)):
            break
        log.loc[t] = log.loc[nxt] - g.loc[nxt]
        log = log.sort_index()
    # Rescale to the file's level at the latest common quarter.
    common = f.index.intersection(log.index)
    if len(common):
        t = common.max()
        log = log + (np.log(f.loc[t]) - log.loc[t])
    return np.exp(log), info


def refresh(config_path: Path, dry_run: bool, min_corr: float) -> None:
    config = load_config(config_path)
    data_path = Path(config["paths"]["data"])
    sheet, date_col = config["paths"]["sheet"], config["paths"]["date_col"]
    aliases = config.get("country_aliases") or {}
    countries = config["countries"]

    raw = pd.read_excel(data_path, sheet_name=sheet)
    df = raw.copy()
    df[date_col] = pd.to_datetime(df[date_col])
    # File dates are the quarter's last month, first day (1990-03-01) -> quarter end.
    df.index = df[date_col].dt.to_period("Q").dt.to_timestamp(how="end").dt.normalize()

    print("Fetching IMF QNEA (SA, NSA) and CEPALSTAT 286 ...")
    imf_sa, imf_nsa = fetch_imf(countries, "SA"), fetch_imf(countries, "NSA")
    cepal = fetch_cepalstat()
    print(f"  IMF SA: {len(imf_sa)}  IMF NSA: {len(imf_nsa)}  CEPALSTAT: {len(cepal)} countries")

    new_cols, rows = {}, []
    for iso in countries:
        col = aliases.get(iso, iso)
        file_level = df[col] if col in df.columns else pd.Series(index=df.index, dtype=float)
        old_end = file_level.last_valid_index()
        f_raw_log = np.log(file_level.dropna())
        chosen, rejected = None, []
        for name, sa_log, raw_log in candidates(iso, imf_sa, imf_nsa, cepal):
            why = check_source(f_raw_log, raw_log, min_corr)
            if why is None:
                chosen = (name, sa_log, raw_log)
                break
            rejected.append(f"{name}: {why}")
        if chosen is None:
            msg = "no source — unchanged" if not rejected else "UNCHANGED, all sources rejected — " + " | ".join(rejected)
            rows.append((iso, "—", old_end, None, msg))
            continue
        src_name, src_log, src_raw_log = chosen
        level, info = assemble(file_level, src_log, src_raw_log)
        new_cols[col] = level
        note = [f"skipped {r.split(':')[0]}" for r in rejected]
        if info.get("file_was_nsa"):
            note.append("file history was NSA -> now SA")
        if not np.isnan(info.get("corr", np.nan)):
            note.append(f"YoY corr {info['corr']:.2f} over {info['overlap_q']}q")
        if col not in df.columns:
            note.append("NEW column")
        rows.append((iso, src_name, old_end, level.index.max(), "; ".join(note)))

    print(f"\n  {'iso':<5}{'source':<36}{'file end':<11}{'new end':<11}note")
    for iso, src, a, b, note in rows:
        fa = f"{a:%Y-%m}" if a is not None and not pd.isna(a) else "—"
        fb = f"{b:%Y-%m}" if b is not None and not pd.isna(b) else "—"
        print(f"  {iso:<5}{src:<36}{fa:<11}{fb:<11}{note}")

    if dry_run:
        print("\n  DRY RUN — no file written.")
        return

    end = max([df.index.max()] + [s.index.max() for s in new_cols.values()])
    idx = pd.date_range(df.index.min(), end, freq="QE")
    out = df.reindex(idx)
    for col, s in new_cols.items():
        out[col] = s.reindex(idx).combine_first(out[col]) if col in out.columns else s.reindex(idx)
    # Rebuild the helper columns in the file's own convention.
    out[date_col] = idx.to_period("Q").to_timestamp(how="end").to_period("M").to_timestamp()
    if "trim" in out.columns:
        out["trim"] = idx.quarter
    yr_col = next((c for c in raw.columns if str(c).lower().startswith("a") and str(c) != date_col
                   and str(c) not in countries and len(str(c)) <= 4), None)
    if yr_col is not None:
        out[yr_col] = idx.year
    out = out[[c for c in raw.columns] + [c for c in out.columns if c not in raw.columns]]

    backup_dir = data_path.parent / "backups"
    backup_dir.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = backup_dir / f"{data_path.stem}_{stamp}{data_path.suffix}"
    shutil.copy2(data_path, backup)
    print(f"\n  Backup written: {backup}")
    out.to_excel(data_path, sheet_name=sheet, index=False)
    print(f"  Saved: {data_path}  (rows {len(out)}, last quarter {idx.max():%Y-%m})")


def _cli():
    p = argparse.ArgumentParser(description="Rebuild lac_gdp.xlsx from IMF QNEA + CEPALSTAT")
    p.add_argument("--config", default=str(CONFIG_PATH))
    p.add_argument("--dry-run", action="store_true", help="Report what would change without writing")
    p.add_argument("--min-corr", type=float, default=0.8,
                   help="Reject a source whose YoY growth correlates below this with the "
                        "existing file over their pre-2020 overlap (default 0.8)")
    a = p.parse_args()
    refresh(Path(a.config), a.dry_run, a.min_corr)


if __name__ == "__main__":
    _cli()
