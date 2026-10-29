"""
Fetch bilateral exchange rate (national currency / USD) from Yahoo Finance for
the LAC countries with their own currency, compute the 12-month % change
(er_yoy, sheet {ISO}_M) and keep the level (er, sheet {ISO}_M_raw), and merge
into data/lac_exog.xlsx.

Pegged / dollarized currencies will have near-zero variance and will be dropped
by VIF pruning or significance screening in the pipeline automatically.

Usage:
    python scripts/fetch_er_yoy.py [--dry-run] [--existing-only]
"""
import argparse
import sys
import time
import warnings
import numpy as np
import pandas as pd
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts._exog_io import merge_into_workbook  # noqa: E402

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
    "CHL": "CLP=X",   # until 2026-10-27 a hand-curated er_yoy (ending 2026-05) was kept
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
    return pd.read_excel(EXOG_PATH, sheet_name=None)


def main(dry_run: bool = False, existing_only: bool = False):
    try:
        existing = load_existing_sheets()
    except Exception as e:
        print(f"Could not read {EXOG_PATH}: {e}")
        print("Close the file in Excel if it is open, then retry.")
        return

    sheets = {}
    for iso3, ticker in FX_TICKERS.items():
        sheet_name = f"{iso3}_M"

        print(f"{iso3} ({ticker}): fetching ...", end=" ", flush=True)
        level = fetch_fx_monthly(ticker)
        if level is None or level.empty:
            print("no data")
            continue

        if level.std() < 1e-4:
            print("constant (pegged) — skipped")
            continue

        # The level goes to {ISO}_M_raw as `er`: the pipeline turns it into the GDP
        # target's form (quarterly change); er_yoy already matches CPI.
        sheets[f"{iso3}_M_raw"] = level.resample("MS").first().ffill().rename("er").to_frame()

        er = er_yoy_from_level(level)
        er.name = "er_yoy"
        print(f"OK  ({len(er)} obs, {er.index[0].date()} – {er.index[-1].date()})")
        sheets[sheet_name] = er.to_frame()

    if not sheets:
        print("\nNo new data fetched — nothing to write.")
        return

    # Merge-safe write (scripts/_exog_io.py): er_yoy is replaced and EXTENDED to
    # the newest month (the old reindex-onto-existing-dates write never added
    # months); every other column and sheet is kept; a backup is written first.
    print(f"\nMerging into {EXOG_PATH}:")
    merge_into_workbook(EXOG_PATH, sheets, date_col="date", dry_run=dry_run,
                        existing_only=existing_only)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch er_yoy and merge it into the exog workbook")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch and report column changes without writing")
    parser.add_argument("--existing-only", action="store_true",
                        help="Only refresh sheets/columns already in the workbook")
    args = parser.parse_args()
    main(dry_run=args.dry_run, existing_only=args.existing_only)
