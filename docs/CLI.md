# Command reference

Every runnable entry point in the repo. **Run all commands from the repo root.** Config paths,
`data/…` paths and the scripts' `sys.path` setup all assume the repo root is the working directory.

For a production round you only need the first command. The rest are the steps it runs, and each
one is still runnable on its own.

| Command | Purpose | Writes to |
|---|---|---|
| [`run_round.py`](#run_roundpy) | **Everything:** preflight, refresh all data, forecast, WEO compare, snapshot | `data/` (via the steps) + `<diag_dir>/<run_id>/` |
| [`pipeline.py`](#pipelinepy) | Forecast only, on the data already in `data/` | `<diag_dir>/<run_id>/` |
| [`scripts/rebuild_report.py`](#scriptsrebuild_reportpy) | Rebuild a run's report and tables from `results.pkl` (no re-forecast) | that run folder |
| [`scripts/refresh_hub.py`](#scriptsrefresh_hubpy) | Staleness-aware refresh of the DDE-Data-Hub CPI + expectations caches (no email) | DDE-Data-Hub `data/cache/…`, `data/curated/expectations_12m.*` |
| [`scripts/refresh_cpi_from_sources.py`](#scriptsrefresh_cpi_from_sourcespy) | CPI country columns: CEPALSTAT history + DDE-Data-Hub recent months | `data/lac_cpi.xlsx` (+ backup) |
| [`scripts/refresh_gdp_from_sources.py`](#scriptsrefresh_gdp_from_sourcespy) | GDP from IMF QNEA + CEPALSTAT, all seasonally adjusted | `data/lac_gdp.xlsx` (+ backup) |
| [`scripts/refresh_expectations_from_hub.py`](#scriptsrefresh_expectations_from_hubpy) | 12-month inflation expectations (`cpi_exp`) | `data/lac_exog.xlsx` (+ backup) |
| [`scripts/fetch_er_yoy.py`](#scriptsfetch_er_yoypy) | Exchange-rate YoY from Yahoo Finance | `data/lac_exog.xlsx` (merge-safe, + backup) |
| [`scripts/fetch_global_exog.py`](#scriptsfetch_global_exogpy) | Global covariates from FRED + NY Fed | `data/lac_exog.xlsx` (merge-safe, + backup) |
| [`scripts/fetch_country_exog.py`](#scriptsfetch_country_exogpy) | Country covariates from FRED + IMF SDMX API | `data/lac_exog.xlsx` (merge-safe, + backup) |
| [`scripts/weo_scatter_report.py`](#scriptsweo_scatter_reportpy) | "Ours vs IMF WEO" chart from an existing run | `weo_comparison.html` next to the input |

---

## `run_round.py`

```bash
python run_round.py --config configs/cpi.yaml --dry-run
```

```bash
python run_round.py --config configs/cpi.yaml
```

```bash
python run_round.py --config configs/gdp.yaml
```

| Flag | Default | Meaning |
|---|---|---|
| `--config PATH` | required | `configs/cpi.yaml` or `configs/gdp.yaml` |
| `--dry-run` | off | Run every data step in preview mode (nothing written), then stop before forecasting |
| `--skip-data` | off | Skip the refresh/fetch steps and forecast on the data already in `data/` |
| `--adopt-new-covariates` | off | Let the fetchers **add** new covariate columns and sheets. By default they only refresh columns already in the workbook, so the candidate covariate set never changes silently between rounds |
| `--no-hub-refresh` | off | CPI: skip the DDE-Data-Hub refresh step; use the hub caches as they are |
| `--force-hub` | off | CPI: refresh the hub caches even if the staleness rules say they're current (spends Alphacast downloads) |
| `--max-hub-age-days N` | `35` | CPI: stop if the DDE-Data-Hub cache is still older than N days after the hub step |
| `--allow-stale-hub` | off | CPI: continue despite a stale hub cache |

**Steps.** Essential steps stop the round on failure; the others warn, and the round continues on
the previous values.

| # | Step | CPI | GDP | Essential |
|---|---|---|---|---|
| 1 | Preflight: input workbooks not open in Excel; uncommitted `data/` changes (warning only) | ✓ | ✓ | yes |
| 2 | `refresh_hub.py`: DDE-Data-Hub CPI + expectations caches, only if stale, never emails | ✓ | | no |
| 2′ | Hub cache age check (stop if > `--max-hub-age-days`) | ✓ | | yes |
| 2a | `refresh_cpi_from_sources.py` | ✓ | | yes |
| 2b | `refresh_gdp_from_sources.py` | | ✓ | yes |
| 2c | `refresh_expectations_from_hub.py` | ✓ | | no |
| 2d | `fetch_er_yoy.py`, `fetch_global_exog.py`, `fetch_country_exog.py` (`--existing-only` unless `--adopt-new-covariates`) | ✓ | ✓ | no |
| 3 | `pipeline.main`: countries, regional bottom-up medians + benchmark, report, Excel | ✓ | ✓ | yes |
| 4 | `weo_scatter_report.py` on this run's `forecasts.xlsx` | ✓ | | no |
| 5 | Snapshot `inputs/` (config + target + exog workbooks), `manifest.json` (git commit, input MD5s, step statuses), `round.log` | ✓ | ✓ | — |

**Exit code:** `0` all OK, `1` stopped (an essential step failed), `2` finished with warnings. Two
common warnings are a failed non-essential fetch and countries missing from the run. Uncommitted
`data/` changes are also a warning, which is expected right after a refresh and before you commit.

**DDE-Data-Hub is refreshed for you** (step 2), so there's nothing to run in the hub repo first.
See [`scripts/refresh_hub.py`](#scriptsrefresh_hubpy).

---

## `pipeline.py`

```bash
python pipeline.py --config configs/cpi.yaml
```

| Flag | Required | Meaning |
|---|---|---|
| `--config PATH` | yes | YAML config. Use `configs/cpi.yaml` or `configs/gdp.yaml` (see [CONFIG.md](CONFIG.md)) |

**What it does:**
1. Loads the config.
2. Fetches IMF WEO forecasts. This is non-fatal: on failure it prints `[WEO] fetch failed`.
3. Calls `run_country` for each country. A country that raises is logged and recorded as `None`.
4. Builds the regional forecasts as the bottom-up median of the country forecasts
   (`aggregate_regions`).
5. Unless `regional_benchmark: false`, forecasts each regional median series directly and
   backtests bottom-up, direct and naive. This is reference only
   (`add_regional_benchmark`, see [CONFIG.md](CONFIG.md#regional_benchmark)).
6. Writes the report and Excel dump.

**Reads:** `paths.data` and `exog.exog_data_path`, plus the IMF DataMapper API for WEO. For CPI it
also reads the `md_*` columns, but **only to report** how far our observed median is from CEPAL's
published one (`md_check`).

**Writes:** `<paths.diag_dir>/<YYYY-MM-DD_HHMM>/`: `<cpi|gdp>_report_<date>.html`, `<cpi|gdp>_forecast_tables_<date>.xlsx`, `forecasts.xlsx` (fixed name, read by scripts), `results.pkl`. A second run in
the same minute gets a `_2` suffix instead of overwriting.

**Notes:**
- The WEO indicator comes from `target.weo_indicator`: `PCPIPCH` for CPI and `NGDP_RPCH` for GDP.
- Console output is verbose. `run_round.py` saves it to `round.log`. When running
  `pipeline.py` directly, redirect it somewhere git-ignored, for example
  `> outputs/diagnostics/cpi_run.log 2>&1`.

---

## `scripts/rebuild_report.py`

Rebuilds the report and forecast tables (`<cpi|gdp>_report_<date>.html`, `<cpi|gdp>_forecast_tables_<date>.xlsx`) for an existing run from its `results.pkl`,
without re-forecasting. Use it after changing the report layout.

```bash
python scripts/rebuild_report.py outputs/diagnostics/cpi/2026-10-15_0930
```

With no argument it uses the newest run that has a `results.pkl`. Runs from before 2026-10-15
don't have one; re-forecast them once with `run_round.py --skip-data`.

---

## `scripts/refresh_hub.py`

Refreshes the DDE-Data-Hub caches this pipeline reads, and **only when they're stale**, so
Alphacast downloads aren't spent on data that can't have changed. It calls the hub's own fetch
functions directly. It **never runs `report.py` and never sends email**: as a guard, it replaces
the hub's email modules with stubs that raise if anything calls them. The hub must share this
Python environment (the base miniconda env).

```bash
python scripts/refresh_hub.py --dry-run
```

| Flag | Default | Meaning |
|---|---|---|
| `--dry-run` | off | Print the plan and `Alphacast downloads planned: N`; call no paid API, write nothing |
| `--min-age-days N` | `3` | Never re-pull a cache younger than this |
| `--max-age-days N` | `7` | Re-pull a stale cache at most this often |
| `--force` | off | Ignore the staleness rules (the hub's own 1-day CPI cache still applies) |
| `--hub-root PATH` | `$DDE_HUB_ROOT`, then `C:/DS_ML/CEPAL/DDE-Data-Hub` | Hub checkout |

| Hub cache | Cost | Pulled when |
|---|---|---|
| CPI, Alphacast 46004 | 1 download | The cache is at least `--min-age-days` old **and** either at least `--max-age-days` old, or CEPALSTAT (free) already has a newer month for some country |
| Expectations COL 6355, MEX 37017, PER 5977 | 1 download each | The cache's latest month is before the previous calendar month **and** the cache is at least `--max-age-days` old. If a dataset is still behind right after a pull, Alphacast itself is lagging, so it's retried weekly rather than every run |
| Expectations BRA (BCB Focus), CHL (BCCh) | free | Every run |

After fetching, it re-curates `data/curated/expectations_12m.parquet` from the caches. A failed
fetch is reported, and the previous cached values stay in use (exit code 2).

**Writes (in DDE-Data-Hub):**
- `data/cache/46004_LAC_5/…` and `data/cache/{6355,37017,5977,bcb_focus_exp12m,bcch_exp12m}/…`;
- `data/curated/expectations_12m.{parquet,csv}`.

---

## `scripts/refresh_cpi_from_sources.py`

Refreshes the 33 country columns of `data/lac_cpi.xlsx` (CPI inflation, YoY %) from two sources:

| Source | Role | Notes |
|---|---|---|
| **CEPALSTAT** indicator 365 (`api-cepalstat.cepal.org`) | **History** | CEPAL's published monthly CPI *index*, from 1981; YoY is computed after repairing known rebasing breaks |
| **DDE-Data-Hub** cache (Alphacast LAC-5, dataset 46004) | **Trailing 24 months** | Published YoY; newest prints and recent revisions |

```bash
python scripts/refresh_cpi_from_sources.py --dry-run
```

| Flag | Default | Meaning |
|---|---|---|
| `--config PATH` | `configs/cpi.yaml` | Data path, sheet, date column, country list |
| `--dry-run` | off | Print what would change without writing anything |
| `--max-age-days N` | `35` | Warn if the hub cache is older than N days (`run_round.py` turns this into a stop) |
| `--hub-root PATH` | `$DDE_HUB_ROOT`, then `C:/DS_ML/CEPAL/DDE-Data-Hub` | DDE-Data-Hub checkout |
| `--hub-wins-months N` | `24` | Trailing window in which the hub takes precedence over CEPALSTAT |

**Precedence per country-month:**
- In the trailing window: hub, then CEPALSTAT, then the existing file value.
- In history: CEPALSTAT, then hub, then the existing file value.

The existing value survives only where **neither** source has the month. As of 2026-10 that is
55 cells: BLZ 48, BRB 2, CUB 3, SUR 2. The script lists them on every run.

**Rebasing breaks.** CEPALSTAT splices base changes into the index level, so a rebase looks like a
one-month jump that corrupts the 12 YoY values spanning it. A genuine shock looks the same:
Cuba's 2021-01 currency unification shows +36.5% in a month. So breaks are **not auto-corrected**:
- **Verified breaks are listed** in `KNOWN_REBASES` (CHL, GTM, MEX, GUY at 2010-01) and repaired
  by chain-linking. That cut those 2010 YoY errors from 25–55pp to under 1.3pp, checked against
  CEPAL's former working copy.
- **Any other January jump** above 15% with calm neighbouring months is printed as
  `[review] unlisted January jumps`. Today only CUB 2021-01 appears, and it's genuine. If a new
  one shows up, check it; if it's a rebase, add it to `KNOWN_REBASES`.

**Output to read:**
- new months;
- countries with new observations;
- changed values;
- cells kept from the old file;
- `[review]` jumps.

The first run after switching to CEPALSTAT changes about 700 historical values across 26
countries (SUR, HND, DMA, HTI, CUB, LCA, BRB, BHS and others). Those are revisions plus months
the old file didn't have.

**Touches:** country columns only. The date index is extended forward to the newest month either
source has, and is never truncated. `md_*`, `R01…R07` and `PMC_*` are preserved verbatim; they
are frozen, since their only source was the deleted working copy.

**Reads:** CEPALSTAT, plus `<hub>/data/cache/46004_LAC_5/46004_LAC_5.parquet` and
`…/state/state_obj.json` (for the cache age). **Writes:** `data/backups/lac_cpi_<timestamp>.xlsx`,
then `data/lac_cpi.xlsx`.

The hub cache itself is refreshed by [`scripts/refresh_hub.py`](#scriptsrefresh_hubpy), which
`run_round.py` runs first. That does it without `report.py` and without email.

---

## `scripts/refresh_gdp_from_sources.py`

Rebuilds `data/lac_gdp.xlsx` (quarterly real GDP levels) from public sources. **Every output series
is seasonally adjusted.**

```bash
python scripts/refresh_gdp_from_sources.py --dry-run
```

| Flag | Default | Meaning |
|---|---|---|
| `--config PATH` | `configs/gdp.yaml` | Countries, aliases, data path |
| `--dry-run` | off | Print the per-country source table without writing |
| `--min-corr X` | `0.8` | Reject a source whose YoY growth correlates below X with the existing file (pre-2020 overlap) |

**Source choice per country.** The freshest source that passes the checks wins. On ties the order
is IMF SA, then IMF NSA, then CEPALSTAT.

| Source | Endpoint | Treatment |
|---|---|---|
| IMF QNEA, SA | `api.imf.org` `QNEA/{c}.B1GQ.Q.SA.XDC.Q` | Used as-is. If the "SA" series is still seasonal (e.g. DOM), it is STL-adjusted |
| IMF QNEA, NSA | `QNEA/{c}.B1GQ.Q.NSA.XDC.Q` | STL-adjusted (statsmodels, period 4, robust) |
| CEPALSTAT 286 | `api-cepalstat.cepal.org` indicator 286, GDP member 21046 | Base-year vintages chain-linked backwards by growth, then STL-adjusted |

**Checks**, per source:
1. No |YoY| above 40pp outside 2020–21. A bigger jump is a units or base-year break inside the
   series, as found in IMF JAM, IMF SLV and CEPALSTAT TTO and GUY.
2. YoY correlation of at least `--min-corr` with the existing file. YoY is used rather than
   quarter-on-quarter growth because it doesn't depend on the seasonal-adjustment method.

A failing source falls through to the next one. If none pass, the country is left unchanged and
flagged.

**Assembly:**
- The series is the source's SA log level.
- Quarters before the source starts are back-filled from the file's own growth, STL-adjusted first
  if the file column was unadjusted.
- The result is rescaled to the file's level at the latest common quarter. Scale is irrelevant to
  the model, which works in log-differences.

**Coverage as of 2026-10:**

| Status | Countries |
|---|---|
| Automated, 20 | ARG, BRA, CHL, COL, CRI, MEX, HND (IMF SA); PRY, PER, URY, GTM, NIC, TTO, VCT (IMF NSA + STL); DOM (mislabelled SA, + STL); BOL, ECU, SLV, LCA (CEPALSTAT + STL); BLZ (new column) |
| Every source rejected, file kept | PAN, BHS, JAM, GUY |
| No source at all | HTI, ATG, BRB, DMA, GRD |

GTM and NIC change from unadjusted to adjusted history.

---

## `scripts/refresh_expectations_from_hub.py`

Writes 12-month-ahead inflation expectations (`cpi_exp`) for BRA, CHL, COL, MEX and PER into the
`{ISO}_M` sheets of `data/lac_exog.xlsx`, from the hub's curated panel.

```bash
python scripts/refresh_expectations_from_hub.py --dry-run
```

| Flag | Default | Meaning |
|---|---|---|
| `--config PATH` | `configs/cpi.yaml` | Source of `exog.exog_data_path` and `exog.date_col` |
| `--dry-run` | off | Preview only |

`DDE_HUB_ROOT` is honoured. **Precedence:** the hub wins on overlap, and the file value is kept
where the hub has a gap. **Reads:** `<hub>/data/curated/expectations_12m.parquet`. If it's
missing, run `python -m workflows.expectations` in DDE-Data-Hub.

---

## `scripts/fetch_er_yoy.py`

Downloads bilateral exchange rates (local currency per USD) from Yahoo Finance, computes the
12-month % change as `er_yoy`, and merges it into each `{ISO}_M` sheet.

```bash
python scripts/fetch_er_yoy.py --dry-run --existing-only
```

| Flag | Default | Meaning |
|---|---|---|
| `--dry-run` | off | Fetch and report the per-sheet changes without writing |
| `--existing-only` | off | Refresh only sheets that already exist; don't create new `{ISO}_M` sheets |

- Writes go through the merge-safe helper, which keeps all other columns and sheets and makes a
  backup first.
- `er_yoy` is **extended to the latest month**. The old write realigned new data onto the sheet's
  existing dates, so `er_yoy` never gained months.
- CHL is skipped if it already has a curated `er_yoy`, and pegged currencies (std < 1e-4) are
  skipped.
- Yahoo's monthly bar for the current month is partial.

---

## `scripts/fetch_global_exog.py`

Pulls global covariates and transforms each one (`none`, `log_diff` or `diff`):
- **Monthly:** FEDFUNDS, Brent, food, metals, copper and US CPI from FRED, plus GSCPI from the NY
  Fed.
- **Daily, averaged to monthly:** VIX, UST10Y, DXY and the 10y–2y curve.
- **Quarterly:** US GDP.

```bash
python scripts/fetch_global_exog.py --dry-run
```

| Flag | Default | Meaning |
|---|---|---|
| `--dry-run` | off | Fetch and print per-sheet column changes, write nothing |
| `--existing-only` | off | Only refresh columns already in the workbook; never add sheets or columns |

The output path comes from `exog.exog_data_path` in `configs/gdp.yaml` (the same file for both
targets). Sheets: `global_M`, `global_M_raw`, `global_Q`, `global_Q_raw`.

**Merge-safe write** (`scripts/_exog_io.py`):
- Fetched columns replace same-named columns. The whole column is replaced, so dates the fetch
  doesn't cover become empty.
- Everything else is preserved, and a backup goes to `data/backups/` first.

**Adopting new covariates** (without `--existing-only`) adds `METALS`, `COPPER`, `US_CPI` and
`global_Q` (`US_GDP`). That changes every country's candidate covariate set, so do it deliberately
with `run_round.py --adopt-new-covariates`, and compare against the previous round.

**Known issue (2026-10):** the GSCPI download fails (`Excel file format cannot be determined`); the
NY Fed file at that URL changed. The other series still fetch.

---

## `scripts/fetch_country_exog.py`

Pulls country covariates and merges them into `{ISO}_M` / `{ISO}_M_raw`:
- **FRED:** BRL/USD and iron ore for BRA, MXN/USD for MEX, copper for CHL.
- **IMF SDMX API** (`api.imf.org`): one request per series covering all 32 LAC countries. The
  legacy IFS API is retired, so the old IFS series map to new dataflows:

| Label | Dataflow | Series key | Old IFS id | Note |
|---|---|---|---|---|
| `FX_USD` | `ER` | `XDC_USD.PA_RT` | `ENDA_XDC_USD_RATE` | Period-average local currency per USD |
| `POLICY_RATE` | `MFS_IR` | `MFS166_RT_PT_A_PT` | `FPOLM_PA` | Monetary-policy-related rate |
| `LENDING_RATE` | `MFS_IR` | `MFS162_RT_PT_A_PT` | `FILR_PA` | Domestic-currency lending rate |
| `MONEY_BASE` | `MFS_CBS` | `S121_L_MB_CBS.XDC` | `FMB_USD` | **Now in domestic currency, not USD** |
| `IND_PROD` | `PI` | `IND.IX` | `AIP_IX` | Coverage is thin in LAC |

```bash
python scripts/fetch_country_exog.py --dry-run
```

| Flag | Default | Meaning |
|---|---|---|
| `--dry-run` | off | Fetch and print per-sheet column changes, write nothing |
| `--existing-only` | off | Only refresh columns already in the workbook |

**Adopting new covariates** adds 2–7 covariates per `{ISO}_M` sheet. It also creates `_M` sheets
for ECU, SLV, PAN, JAM, KNA, LCA, VCT, SUR and VEN, which today run on global covariates only.
This is a methodology change, so compare a full round before and after.

---

## `scripts/weo_scatter_report.py`

Scatter of our headline annual forecast against IMF WEO, by country-year for 2026 and 2027. It
reads an existing `forecasts.xlsx`. The axes use a symmetric-log scale, and gaps above 2pp are
flagged.

```bash
python scripts/weo_scatter_report.py outputs/diagnostics/cpi/2026-07-01_1721/forecasts.xlsx
```

| Arg | Default | Meaning |
|---|---|---|
| `[xlsx]` (positional) | most recent `outputs/diagnostics/cpi/*/forecasts.xlsx` | Run to compare |

Writes `weo_comparison.html` next to the input. CPI-only.

---

## Environment variables

| Variable | Used by | Default |
|---|---|---|
| `DDE_HUB_ROOT` | `refresh_*_from_hub.py`, `run_round.py` preflight | `C:/DS_ML/CEPAL/DDE-Data-Hub` |
