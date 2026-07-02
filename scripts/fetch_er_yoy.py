"""
Fetch bilateral exchange rate (national currency / USD) from Yahoo Finance for
all 26 LAC countries, compute 12-month YoY pct change (er_yoy), and merge into
data/lac_exog.xlsx — consistent with the existing CHL_M:er_yoy column.

Pegged / dollarized currencies will have near-zero variance and will be dropped
by VIF pruning or significance screening in the pipeline automatically.

Usage:
    python scripts/fetch_er_yoy.py
"""
import time
import warnings
import numpy as np
import pandas as pd
from pathlib import Path

EXOG_PATH = Path("data/lac_exog.xlsx")
START = "1995-01-01"

# ISO-3 → Yahoo Finance FX ticker (national currency per USD)
# XCD covers ATG, DMA, GRD (Eastern Caribbean Dollar — fixed peg since 1976)
FX_TICKERS = {
    "ARG": "ARS=X",
    "BOL": "BOB=X",
    "BRA": "BRL=X",
    "COL": "COP=X",
    "PRY": "PYG=X",
    "PER": "PEN=X",
    "URY": "UYU=X",
    "CRI": "CRC=X",
    "GTM": "GTQ=X",
    "HTI": "HTG=X",
    "HND": "HNL=X",
    "MEX": "MXN=X",
    "NIC": "NIO=X",
    "DOM": "DOP=X",
    "ATG": "XCD=X",
    "BHS": "BSD=X",
    "BRB": "BBD=X",
    "BLZ": "BZD=X",
    "DMA": "XCD=X",
    "GRD": "XCD=X",
    "GUY": "GYD=X",
    "TTO": "TTD=X",
    # CHL has curated er_yoy already — skip
    # ECU, SLV, PAN are dollarized — skip
}


def fetch_fx_monthly(ticker: str) -> pd.Series | None:
    import yfinance as yf
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = yf.download(ticker, start=START, interval="1mo", progress=False, auto_adjust=True)
    if df is None or df.empty:
        return None
    close = df["Close"]
    if hasattr(close, "columns"):
        close = close.iloc[:, 0]
    close = close.dropna()
    close.index = pd.to_datetime(close.index).to_period("M").to_timestamp(how="start")
    close.index.name = "date"
    return close.rename(ticker)


def er_yoy_from_level(level: pd.Series) -> pd.Series:
    # Resample to strict MS grid first — yfinance can have missing months for
    # thinly-traded or pegged currencies, which would leave gaps in the YoY series.
    level = level.resample("MS").first().ffill()
    return level.pct_change(12).dropna() * 100


def load_existing_sheets() -> dict[str, pd.DataFrame]:
    if not EXOG_PATH.exists():
        return {}
    sheets = {}
    xl = pd.ExcelFile(EXOG_PATH)
    for name in xl.sheet_names:
        sheets[name] = xl.parse(name)
    return sheets


def main():
    try:
        existing = load_existing_sheets()
    except Exception as e:
        print(f"Could not read {EXOG_PATH}: {e}")
        print("Close the file in Excel if it is open, then retry.")
        return

    new_sheets = dict(existing)
    updated = []

    for iso3, ticker in FX_TICKERS.items():
        sheet_name = f"{iso3}_M"

        # Skip CHL — curated series already present
        if iso3 == "CHL":
            existing_cols = list(existing.get(sheet_name, pd.DataFrame()).columns)
            if "er_yoy" in existing_cols:
                print(f"CHL: er_yoy already present — keeping curated series")
                continue

        print(f"{iso3} ({ticker}): fetching ...", end=" ", flush=True)
        level = fetch_fx_monthly(ticker)
        if level is None or level.empty:
            print("no data")
            continue

        if level.std() < 1e-4:
            print("constant (pegged) — skipped")
            continue

        er = er_yoy_from_level(level)
        er.name = "er_yoy"
        print(f"OK  ({len(er)} obs, {er.index[0].date()} – {er.index[-1].date()})")

        if sheet_name in new_sheets:
            df = new_sheets[sheet_name].copy()
            if "date" in df.columns:
                df["date"] = pd.to_datetime(df["date"])
                df = df.set_index("date")
            if "er_yoy" in df.columns:
                df = df.drop(columns=["er_yoy"])
            er_aligned = er.reindex(df.index)
            df["er_yoy"] = er_aligned.values
            df = df.reset_index()
        else:
            df = er.reset_index()
            df.columns = ["date", "er_yoy"]

        new_sheets[sheet_name] = df
        updated.append(iso3)

    if not updated:
        print("\nNo new data fetched — nothing to write.")
        return

    print(f"\nUpdated: {updated}")
    print(f"Writing {EXOG_PATH} ...")
    try:
        with pd.ExcelWriter(EXOG_PATH, engine="openpyxl") as w:
            for sheet, df in new_sheets.items():
                df.to_excel(w, sheet_name=sheet, index=False)
        print("Done.")
    except PermissionError:
        fallback = EXOG_PATH.with_name("lac_exog_er_updated.xlsx")
        print(f"  Permission denied (file open in Excel?) — writing to {fallback} instead.")
        with pd.ExcelWriter(fallback, engine="openpyxl") as w:
            for sheet, df in new_sheets.items():
                df.to_excel(w, sheet_name=sheet, index=False)
        print(f"  Close Excel, then rename {fallback.name} → lac_exog.xlsx")


if __name__ == "__main__":
    main()
