# Data reference

All inputs live in `data/` as Excel workbooks and are tracked in git. **Every forecast input is
refreshed from a source by `run_round.py`; nothing in the forecasting path is updated by hand.**
Commit the workbooks after a round to keep a reproducible data vintage. Each run folder also
stores an exact copy in `inputs/`, plus MD5s in `manifest.json`. Refresh backups go to
`data/backups/`, which is git-ignored.

## At a glance

| File | Used by | Freq | Refreshed by |
|---|---|---|---|
| `lac_cpi.xlsx` | CPI target | M | `refresh_cpi_from_sources.py` (CEPALSTAT history + hub recent months) |
| `lac_gdp.xlsx` | GDP target | Q | `refresh_gdp_from_sources.py` (IMF QNEA + CEPALSTAT) |
| `lac_exog.xlsx` | Covariates, both targets | M / Q / D | `refresh_expectations_from_hub.py`, `fetch_er_yoy.py`, `fetch_global_exog.py`, `fetch_country_exog.py` |
| `phillips_curve_inputs.xlsx` | **Not the pipeline.** Phillips-curve notebooks only | Q | Separate project |
| `legacy/arg_manual_exog.xlsx` | Not read. `ARG_Q`/`ARG_D` hand-curated series, removed from the pipeline 2026-10 | Q / D | — |
| `countries_exog.xlsx`, `scripts/data/global_exog*.xlsx` | Not read (legacy) | — | — |

Any `~$*.xlsx` in `data/` is an Excel lock file. Those are git-ignored, and `run_round.py`'s
preflight stops if an input workbook is actually open.

---

## `lac_cpi.xlsx`: CPI target

One sheet, `Sheet1`, with a `date` column (month start, from 2003-01).

| Columns | Meaning | Source |
|---|---|---|
| `ARG … TTO` (33 ISO-3) | CPI inflation, **YoY %** | Trailing 24 months: Alphacast LAC-5 via DDE-Data-Hub. History: CEPALSTAT 365 (see [precedence](#precedence-and-vintages)) |
| `md_R01 … md_CAR13` | CEPAL's **published** regional medians, frozen at 2026-03 | From CEPAL's former working copy (deleted 2026-10). **Not an input**: only compared against (`md_check`) |
| `R01 … CAR13`, `PMC_*` | Former working-copy aggregates and auxiliary series, frozen | Not read |

How the pipeline uses it:
- `load_country` reads one country column, applies `truncate_from`, and resamples to month start.
- **Regional medians are computed from the country columns**, as a skipna cross-country median.
  That is the same rule as CEPAL's `md_*`, and it reproduced `md_*` on 99.6–100% of months when fed
  the old working copy's country data. On today's sources it differs; see
  [precedence](#precedence-and-vintages).
- `md_*` stays in the file only so the report can show how far our observed median is from the
  published one.

## `lac_gdp.xlsx`: GDP target

One sheet, `Sheet1`. Each row is one quarter:
- `date` (the quarter's last month, e.g. 1990-03-01), plus helper columns `trim` and `año`;
- one column per country with the **level of quarterly real GDP, seasonally adjusted**;
- two non-ISO column names, `HON` and `BHM`, mapped via `country_aliases`.

The config's `transform: log` turns it into log-differences.

The source table and checks are in
[CLI.md](CLI.md#scriptsrefresh_gdp_from_sourcespy). As of 2026-10:
- **20 countries are automated.**
- **PAN, BHS, JAM and GUY** keep their existing file values, because every source fails the checks
  against them (sources disagree with the file, or the source has a series break).
- HTI, ATG, BRB, DMA and GRD have no quarterly source at all.

Those 9 are the only remaining manual data; see [open data issues](#open-data-issues).

## `lac_exog.xlsx`: covariates

One workbook holds global and country covariates. **The sheet name is the contract**:

| Sheet | Loaded by | Meaning |
|---|---|---|
| `global_M`, `global_Q`, `global_D` | `load_global_exog`, every country | Global drivers, already transformed |
| `{ISO}_M`, `{ISO}_Q`, `{ISO}_D` | `load_country_exog` | Country drivers |
| `*_raw` | not loaded | Untransformed levels, for reference |

Values must **already be transformed**. The pipeline itself:
- resamples to the target frequency;
- prunes by VIF and significance;
- projects forward with ARIMA(1,d,0).

**Contents (2026-10).** 25 sheets:
- `global_M`: FEDFUNDS, POILBREUSDM, PFOODINDEXM, VIX, UST10Y, DXY, YIELD_CURVE.
- 23 `{ISO}_M` sheets: `er_yoy`, plus `cpi_exp` for BRA, CHL, COL, MEX and PER.

There are no country sheets for ECU, VEN, CUB, SLV, PAN, JAM, KNA, VCT, LCA or SUR, so those
countries run on global covariates only. No `_Q` or `_D` sheets remain: the gap sheets moved out
(below), and `ARG_Q`/`ARG_D` were dropped.

| Column | Produced by | Notes |
|---|---|---|
| `er_yoy` | `fetch_er_yoy.py` | 12m % change, local currency per USD. CHL's curated series is kept |
| `cpi_exp` | `refresh_expectations_from_hub.py` | 12-month-ahead expectations, percent. A candidate covariate for BRA, CHL, COL, MEX and PER. Runs before 2026-10-14 always dropped it through a VIF bug |
| `global_*` | `fetch_global_exog.py` | `--adopt-new-covariates` would add METALS, COPPER, US_CPI, `global_Q` |
| `FX_USD, POLICY_RATE, LENDING_RATE, MONEY_BASE, IND_PROD` | `fetch_country_exog.py` | **Not adopted yet**; added only with `--adopt-new-covariates` |

Every script that writes this workbook merges (`scripts/_exog_io.py`) and backs up first. Routine
rounds pass `--existing-only`, so **a refresh can update values but never change which covariates
exist**. Adding covariates is a deliberate `--adopt-new-covariates` round.

**Adding a covariate by hand** isn't recommended any more, because everything should come from a
source. Add a series to one of the fetchers instead, then run a round with
`--adopt-new-covariates`.

## `phillips_curve_inputs.xlsx`: not a pipeline input

`BRA_Q`, `CHL_Q`, `COL_Q`, `MEX_Q` and `PER_Q` hold `rstar, g, z, output gap, real rate gap`:
r\*, trend growth and z are model outputs, and the gaps are derived series. They belong to the
separate Phillips-curve project.

Until 2026-10 they sat in `lac_exog.xlsx`, so the CPI pipeline loaded them as candidate covariates
for those five countries. The notebooks now read them with
`load_country_exog(c, config, path="data/phillips_curve_inputs.xlsx")`.

---

## Precedence and vintages

**CPI** (decided 2026-10):
- In the trailing 24 months, the hub (Alphacast) takes precedence, with CEPALSTAT filling gaps.
- Before that, CEPALSTAT takes precedence, with the hub filling gaps.
- The old file value survives only where neither source has the month (55 cells: BLZ, BRB, CUB
  and SUR).
- CEPAL's working copy is no longer used, and the file has been deleted.

**Why CEPALSTAT for history, and not the hub alone.** Each Alphacast pull returns only about 18
months, and the hub's cached history is patchy: ARG starts in 2017-12, VEN, PER, BRB and BHS in
2011, CUB in 2025. CEPALSTAT is CEPAL's own published database. It is as fresh as the hub (the
same last month for every country) and goes back to 1981.

**What changed versus the old working-copy history** (validated 2026-10, before the working copy
was deleted):
- **Country data:** over 2003+, 4.2% of country-months differ by more than 0.05pp after rebasing
  repair. That is mostly CEPAL's own revisions since the working copy was made: DMA 2020–25 (up
  to 9pp), BRB 2023–24, LCA, CUB 2014–16, ECU 2005 and HTI.
- **Regional medians no longer reproduce CEPAL's published `md_*` exactly.** Two causes: those
  revisions, and the fact that CEPALSTAT has data for countries the working copy left blank in
  about 30% of months, so the median is taken over more countries. Share of months within 0.25pp
  of `md_*`:

  | Region | Within 0.25pp | Largest gap |
  |---|---|---|
  | SUR10 | 98% | 1.7pp |
  | R02 | 85% | 1.4pp |
  | R01 | 81% | 1.0pp |
  | CEN09 | 80% | 1.7pp |
  | CEN10 | 75% | 2.5pp |
  | CAR13 / R07 | 64% | 2.7pp |

  The median **method** is unchanged. The difference is CEPAL's current data versus an older
  snapshot, and the report's `md_ check` column shows it.

**GDP.** Source history replaces file history, and the file is used only to back-fill quarters
before a source starts. Each source must agree with the file on YoY growth (corr ≥ 0.8) to be
used at all.

## Backups

All refreshers and fetchers copy the workbook to
`data/backups/<stem>_<YYYYmmdd_HHMMSS>.xlsx` before writing. To roll back:
1. Copy the backup over the original.
2. Or return to the last committed vintage with `git checkout -- data/<file>`.

## Open data issues

These are the remaining non-automated or questionable inputs, as of 2026-10.

| Issue | Effect | Fix |
|---|---|---|
| Observed regional medians differ from CEPAL's old published `md_*` (CEPALSTAT revisions + wider coverage) | Up to 2.7pp in some months (CAR13) | Accepted (decided 2026-10): current CEPAL data over an old snapshot. `md_check` tracks it |
| 55 CPI cells (BLZ 48, BRB 2, CUB 3, SUR 2) exist in no source | Kept from the old file | Leave, or blank them if you want strictly sourced data |
| GDP for PAN, BHS, JAM, GUY: every source disagrees with the file | Stays at the old manual values | Check which is right. If the source is, rerun with a lower `--min-corr` for those countries |
| GDP for HTI, ATG, BRB, DMA, GRD: no quarterly source | ATG, BRB, DMA and GRD have no data at all; HTI is listed but has no column | Annual data only; would need temporal disaggregation |
| GSCPI URL changed at the NY Fed | GSCPI not fetched | Update `EXTERNAL` in `fetch_global_exog.py` |

## Known upstream (DDE-Data-Hub) caveats

- Alphacast `download_data` returns only about 18 months. The hub's `upsert_cache()` merges fresh
  pulls over cached history, so never overwrite the 46004 cache parquet blindly.
- Several central-bank Excel files in the hub (CRI, NIC, PAN, PRY, SLV, URY) are refreshed by hand.
  The hub's `pan.xlsx` was found to be byte-identical to `ury.xlsx`.
