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
| [`scripts/refresh_cpi_from_sources.py`](#scriptsrefresh_cpi_from_sourcespy) | CPI country columns: DDE-Data-Hub CPI table (recent, official first) + CEPALSTAT history | `data/lac_cpi.xlsx` (+ backup) |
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
| `--no-hub-refresh` | off | CPI: skip the DDE-Data-Hub steps (cache refresh and table rebuild); use the hub as it is |
| `--force-hub` | off | CPI: refresh the hub caches and rebuild its table even if they're current (spends Alphacast downloads) |
| `--hub-etl-max-age-hours N` | `12` | CPI: rebuild the hub table (the hub's ETL) only if it is older than N hours |
| `--max-hub-age-days N` | `35` | CPI: stop if the DDE-Data-Hub CPI table is still older than N days after the hub steps |
| `--allow-stale-hub` | off | CPI: continue despite a stale hub table |

**Steps.** Essential steps stop the round on failure; the others warn, and the round continues on
the previous values.

| # | Step | CPI | GDP | Essential |
|---|---|---|---|---|
| 1 | Preflight: input workbooks not open in Excel; uncommitted `data/` changes (warning only) | ✓ | ✓ | yes |
| 2 | `refresh_hub.py`: DDE-Data-Hub CPI + expectations caches, only if stale, never emails | ✓ | | no |
| 2″ | Hub ETL (`python -m src.etl.run_etl --no-email --no-load`, run in the hub checkout): rebuilds the hub's published table, the forecast's CPI source. Only if the table is older than `--hub-etl-max-age-hours` | ✓ | | no |
| 2′ | Hub CPI table age check (stop if > `--max-hub-age-days`) | ✓ | | yes |
| 2a | `refresh_cpi_from_sources.py` | ✓ | | yes |
| 2b | `refresh_gdp_from_sources.py` | | ✓ | yes |
| 2c | `refresh_expectations_from_hub.py` | ✓ | | no |
| 2d | `fetch_er_yoy.py`, `fetch_global_exog.py`, `fetch_country_exog.py` (`--existing-only` unless `--adopt-new-covariates`) | ✓ | ✓ | no |
| 3 | `pipeline.main`: countries, regional bottom-up medians + benchmark, report, Excel | ✓ | ✓ | yes |
| 4 | `weo_scatter_report.py` on this run's `forecasts.xlsx` | ✓ | | no |
| 5 | Snapshot `inputs/` (config + target + exog workbooks), `manifest.json` (git commit, input MD5s, step statuses), `round.log` | ✓ | ✓ | — |

**Exit code:** `0` all OK, `1` stopped (an essential step failed), `2` finished with warnings. A
step script that exits with `2` (finished, but flagged something to review, such as a truncated
CEPALSTAT response) is shown as WARN and the round continues. Two
common warnings are a failed non-essential fetch and countries missing from the run. Uncommitted
`data/` changes are also a warning, which is expected right after a refresh and before you commit.

**DDE-Data-Hub is refreshed for you** (steps 2 and 2″), so there's nothing to run in the hub repo first. The ETL step writes the hub's curated files (`data/curated/`) and its run stamp, but sends no email and doesn't write the SharePoint workbook; the hub's next normal run loads it.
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
   For CPI with `global_model.enabled`, then fits one model across all countries and blends it 50/50
   into each country's ensemble forecast and backtest (`apply_global`, see
   [CONFIG.md](CONFIG.md#global_model)).
4. Builds the regional forecasts as the bottom-up median of the country forecasts
   (`aggregate_regions`).
5. Unless `regional_benchmark: false`, forecasts each regional median series directly and
   backtests bottom-up, direct and naive. This is reference only
   (`add_regional_benchmark`, see [CONFIG.md](CONFIG.md#regional_benchmark)).
6. For CPI with `scenarios` configured, rebuilds the regional medians from each scenario's
   country paths (`add_scenarios`, see [CONFIG.md](CONFIG.md#scenarios)).
7. Writes the report and Excel dump.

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

## `passthrough.py`

Estimates how much a lasting oil-price rise or currency depreciation moves CPI inflation, one
regression (an ARDL) per country, and writes its own report. It is separate from the forecast and
doesn't change it.

```bash
python passthrough.py --config configs/cpi.yaml
python passthrough.py --config configs/cpi.yaml --countries BRA CHL MEX
python passthrough.py --config configs/cpi.yaml --oil-shock 30 --fx-shock 15
python passthrough.py --config configs/cpi.yaml --forecast-run outputs/diagnostics/cpi/2026-10-27_1557
```

| Flag | Default | Meaning |
|---|---|---|
| `--config` | required | CPI config (GDP is refused) |
| `--countries` | all in the config | Subset to estimate |
| `--oil-shock` | `20` | Percent move in Brent, held from month 1 |
| `--fx-shock` | `10` | Percent depreciation against the USD, held from month 1 |
| `--forecast-run` | newest `<diag_dir>/<YYYY-MM-DD_HHMM>` with a `results.pkl` | Forecast run whose published forecasts the regional figures shift |

**Reads:** `paths.data` (CPI YoY), `global_M_raw` (Brent, DXY, VIX, food) and `{ISO}_M_raw`
(`er`) in the exog workbook, and the forecast run's `results.pkl`. Countries in `force_naive` or
with average inflation above `passthrough.max_mean_inflation` (ARG, CUB, HTI, SUR) are not
estimated ([CONFIG.md](CONFIG.md#passthrough)); `truncate_from` applies. Currencies whose 12-month
change has an SD below 2pp are treated as pegged and get no exchange-rate shock.

**Regional figures** are the published forecast moved by each country's own effect path, then the
same bottom-up median as the forecast, minus the published median. A country's own estimate is
used even when it isn't reliable (zero where it points the wrong way); currencies that don't move
enough to measure get zero; the not-estimated high-inflation countries take the typical path,
which never changes a regional median. The 80% range of each regional figure (in `results.pkl`,
and drawn as whiskers on the report's regional chart) repeats this with 200 coefficient draws per country.

**Writes** `<paths.diag_dir>/passthrough_<YYYY-MM-DD_HHMM>/`: `cpi_passthrough_<date>.html`
(a short summary, a regional chart, oil and currency charts, and a collapsed annex: numbers by
country, which estimates are reliable and why, comparison with published studies, method), `passthrough.xlsx` (sheets `passthrough`, `paths`, `regional`) and `results.pkl`.
Takes a few minutes for all countries. The model and the three checks behind the rating are in
[ARCHITECTURE.md](../ARCHITECTURE.md) and the module docstring of `src/passthrough.py`.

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
| **DDE-Data-Hub** CPI table (`PRE_IPC_M` in `data/curated/master_long.parquet`) | **Trailing 24 months**, and every month newer than CEPALSTAT | The hub's own source ranking: the central bank's or statistics office's value where the hub downloads one (BRA, CHL, CRI, MEX, PER, SLV), Alphacast 46004 for the rest. Newest official prints reach the forecast as soon as the hub has them |
| **CEPALSTAT** indicator 365 (`api-cepalstat.cepal.org`) | **History**, and months the hub lacks | CEPAL's published monthly CPI *index*, from 1981; YoY is computed after repairing known rebasing breaks |

The run prints the hub's newest months by country, marking official sources with `*`.

```bash
python scripts/refresh_cpi_from_sources.py --dry-run
```

| Flag | Default | Meaning |
|---|---|---|
| `--config PATH` | `configs/cpi.yaml` | Data path, sheet, date column, country list |
| `--dry-run` | off | Print what would change without writing anything |
| `--max-age-days N` | `35` | Warn if the hub table is older than N days (`run_round.py` turns this into a stop) |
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

**Reads:** CEPALSTAT, plus `<hub>/data/curated/master_long.parquet` (its file time is the table's
age). **Writes:** `data/backups/lac_cpi_<timestamp>.xlsx`, then `data/lac_cpi.xlsx`.

The hub table is rebuilt by the hub's ETL (`python -m src.etl.run_etl --no-email --no-load`, in
the DDE-Data-Hub checkout), which `run_round.py` runs before this script when the table is more
than 12 hours old. [`scripts/refresh_hub.py`](#scriptsrefresh_hubpy) only refreshes the raw caches.

**Switching to the hub table (2026-10-29)** added September 2026 for BRA, CHL, CRI, MEX, PER and SLV,
and July–September for CRI, which the raw Alphacast cache did not have. It also changed recent values
where the hub's official source or its cleaned series differs: CHL by rounding (≤ 0.07pp), PER
2024-08 to 2024-12 by about +0.4pp (BCRP), LCA and VCT in 2025 (the hub drops a frozen duplicate
Alphacast series).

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
3. The source doesn't end before the file does. A partial or lagging response can never shorten a
   series; the note reads `ends …, before the file`.

A failing source falls through to the next one. If none pass, the country is left unchanged and
flagged, and a kept column with |YoY| above 40pp outside 2020–21 is printed as `[review]`.

**When the file is the outlier.** If every source fails *only* check 2, but two sources agree with
each other (YoY correlation ≥ 0.95, `AGREE_CORR`), the file is judged wrong. The fresher source then
replaces the whole column, with no back-fill from the file. The note reads `file outvoted`. This is
how BHS is sourced: the old manual column swung between −25% and +29% YoY in 2015–19 and changed
units about 75× at 2024Q2, while CEPALSTAT and the IMF agree at a correlation of 1.00.

**Truncated CEPALSTAT.** Since 2026-10-19 the API returns only 19 of its 72 country-vintage series,
alphabetically from Argentina to Costa Rica, and requests for later countries come back empty. When
fewer than 15 countries come back (`CEPAL_MIN_COUNTRIES`), the script prints `[WARN] CEPALSTAT
returned only N countries` and exits with code 2. The missing countries fall back to the IMF or keep
their values. The fault is on CEPAL's side (checked 2026-10-27): its own metadata marks the other 53
series as having no data, a per-country request for them returns nothing, and paging parameters
are ignored. The API also stops silently at 10,000 rows per response; if the GDP request ever hits
that cap, the script refetches one country-vintage at a time (`CEPAL_ROW_CAP`).

**Assembly:**
- The series is the source's SA log level.
- Quarters before the source starts are back-filled from the file's own growth, STL-adjusted first
  if the file column was unadjusted.
- The result is rescaled to the file's level at the latest common quarter. Scale is irrelevant to
  the model, which works in log-differences.

**Coverage as of 2026-10-26** (with CEPALSTAT truncated):

| Status | Countries |
|---|---|
| Refreshed, 18 | BRA, CHL, COL, CRI, MEX, HND (IMF SA); PRY, PER, URY, GTM, NIC, TTO, VCT (IMF NSA + STL); DOM (mislabelled SA, + STL); ARG, BOL, BLZ (CEPALSTAT + STL); BHS (CEPALSTAT + STL, file outvoted) |
| Kept, sources end earlier (CEPALSTAT used to supply them) | ECU, LCA |
| Kept, every source rejected | SLV (IMF NSA has a 407pp break), JAM (IMF NSA disagrees with the file; IMF SA has a break) |
| No source at all | PAN, HTI, ATG, BRB, DMA, GRD, GUY |

VCT is refreshed but its data still ends in 2022Q4, so the pipeline skips it as stale
(`max_stale_periods`, see [CONFIG.md](CONFIG.md#parameters)).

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
- The exchange-rate level is also written to `{ISO}_M_raw` as `er`; GDP uses it as a quarterly
  change (`er_qoq`). Pegged currencies (std < 1e-4) are skipped.
- CHL is computed like every other country since 2026-10-27. Until then a hand-curated `er_yoy` was
  kept; it came from no script, ended 2026-05 and differed from the Yahoo series by 2.8pp on
  average (correlation 0.95).
- `--existing-only` applies to the `*_raw` sheets too: only columns already there are refreshed.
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

A failed download of a covariate the workbook holds makes the script exit with code 2 (WARN in
`run_round.py`): that covariate keeps its old values and is projected from its last month. Under
`--existing-only`, failures of candidates never adopted (GSCPI) don't warn. The same applies to
`fetch_country_exog.py`.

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
