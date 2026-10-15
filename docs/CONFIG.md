# Config reference

`configs/cpi.yaml` and `configs/gdp.yaml` are the single source of truth for what a run does. They
set the countries, regions, horizon, model list and special-case countries. Prefer changing
behaviour here over hard-coding it in Python.

Keys are listed in file order. **Read by** names the code that consumes each key. A key marked
*unused* is present in the YAML but nothing reads it today.

## `project_name`

A free-text label. *Unused.*

## `paths`

| Key | CPI | GDP | Read by | Meaning |
|---|---|---|---|---|
| `data` | `data/lac_cpi.xlsx` | `data/lac_gdp.xlsx` | `data.load_country`, `output._load_published_medians`, `refresh_cpi_from_sources` | Target workbook |
| `sheet` | `Sheet1` | `Sheet1` | same | Sheet within it |
| `date_col` | `date` | `date` | same | Date column name |
| `diag_dir` | `outputs/diagnostics/cpi/` | `outputs/diagnostics/gdp/` | `pipeline.py` | Parent of each run's `<YYYY-MM-DD_HHMM>/` output folder |

## `countries`

The list of ISO-3 codes to run, processed in order. Each country needs a column in `paths.data`;
GDP can map a code to a different column through `country_aliases`.

> **Don't drop countries from a production run.** A regional median is only CEPAL's median when
> every member is present. A reduced set shifts both the observed and the forecast median.

### Running a subset

To validate a code change quickly:

1. Copy the config, for example `configs/cpi.yaml` to `configs/cpi_dev.yaml`.
2. Set `countries` to 2–4 countries. Pick a mix such as `[CHL, BRA, VEN, JAM]`: a clean
   case, a truncated case, the force-naive case and a case with no country covariates.
3. Optionally, point `paths.diag_dir` at `outputs/diagnostics/dev/` so dev runs stay separate from
   production runs.
4. Leave `regions` alone. Members missing from the run are skipped, and years backed by fewer than
   two countries are dropped.

```bash
python pipeline.py --config configs/cpi_dev.yaml
```

To test the regional benchmark quickly, also cut `regions` down to one region whose members are
in the subset, e.g. `SUR10` with `[ARG, BRA, CHL, COL, PER, URY, VEN]`. The direct forecast and
the backtest run once per region.

## `country_aliases` (GDP only)

A `{ISO: column_name}` map for workbook columns that don't use ISO codes. Today these are
`HND: HON` and `BHS: BHM`. Read by `data.load_country`.

## `force_naive` (CPI only)

These countries skip the model bakeoff and are forecast with `naive_seasonal` only. Today the list
is `VEN`, because hyperinflation can't be modelled. The country stays in the panel so the regional
median has the right number of members, and since VEN only sits at the tail of the distribution it
never moves the median. See ARCHITECTURE §3.

## `regions`

A `{region_code: [ISO, …]}` map. **The published regional forecast is the bottom-up median:**
each member country is forecast on its own, then the pipeline takes the **unweighted
cross-country median** of their headline forecasts (ensemble if it beat naive, otherwise naive).
This is built in `output.aggregate_regions`.

Why median-of-country-forecasts, decided 2026-10:
- **Coherence.** The regional number is always the median of the country numbers in the same
  report.
- **Same statistic as the history.** CEPAL's published regional series is a median, so the
  forecast continues it without a break at the seam.
- **Robust to outliers.** A mean would be dominated by VEN's hyperinflation and by ARG.
- **Nothing to model directly.** A median series has no single data-generating process, because
  the median country keeps changing.

### `regional_benchmark`

`regional_benchmark` is a top-level key, `true` by default. When it's on, the pipeline also
forecasts each regional median series **directly**, with the same model suite, global covariates
and eligibility gate a country gets. It then scores bottom-up, direct and naive on one common
backtest (`src/regional.py`):
1. `L` is the last period in which at least half the members have observed data. Members whose
   data ends earlier are carried by their own forecasts in the trailing periods.
2. `H` is the number of steps from `L` to `forecast_end`. Origins are `T_k = L − k·H`, for
   k = 1…5.
3. At each origin, each method refits its production headline models on data ≤ `T_k`. Its
   forecasts to `T_k + H` are scored against the **observed** regional median.

The report and the Excel `regional_benchmark` sheet show the three RMSEs and a Diebold-Mariano
p-value (direct vs bottom-up). **This is reference only; the published number is never
replaced.** It answers how much accuracy, if any, the coherent bottom-up median gives up. Set the
key to `false` to skip it, which saves roughly a third of a full round's run time.

**Observed history.** The observed part of every regional line is our own cross-country median
of the members' data. CEPAL's published `md_*` is no longer spliced in, and is only compared
against (`md_check`); see [DATA.md](DATA.md#precedence-and-vintages).

For CPI, the memberships match CEPAL's `Cod3reg` codes exactly. On the old working copy's country
data, our median reproduces `md_*` on 99.6–100% of months.

| Code | Members (CPI) | Note |
|---|---|---|
| `R01` | all 33 | Latin America & the Caribbean |
| `R02` | 19 | Latin America, **excluding DOM** (CEPAL's definition) |
| `SUR10` | 10 | South America incl. VEN |
| `CEN09` | 9 | Central America incl. CUB and DOM, excl. MEX |
| `CEN10` | 10 | CEN09 + MEX |
| `CAR13` / `R07` | 13 | The Caribbean (two codes for the same set) |

The GDP memberships differ: VEN, CUB, KNA and SUR are absent, and BLZ moves into Central America.
Members listed without a data column are skipped. A region needs at least 2 members with
results. An `md_<code>` column is optional and only enables the `md_check` comparison.

## `truncate_from`

A `{ISO: "YYYY-MM-DD"}` map. Data before this date is discarded for that country, which is how
chronic-inflation and other unusual periods are excluded. Today it holds CPI `ARG`/`BRA` from 2004
and GDP `ARG` from 2003 and `BRA` from 1995. Read by `data.load_country`. **The key must exist**,
even if empty.

## `regimes` (GDP only)

`{ISO: [{name, start}, …]}` defines step dummies: 0 before `start`, 1 from `start` onwards. They
are added as covariates. They go through VIF and significance pruning like any other covariate, so
they survive only if the data supports them. Unlike other covariates, dummies are not z-scored,
and they are projected forward at their last value instead of by ARIMA. Columns are named
`regime_<name>`, and `report.py` holds a human-readable label for each one. Today: ARG `milei`,
`covid` and `macri`. Read by `data.build_regime_dummies`.

## `target`

| Key | CPI | GDP | Meaning |
|---|---|---|---|
| `label` | `cpi_yoy` | `gdp_yoy` | Series name. `gdp_yoy` also switches on GDP level reconstruction (log-diff forecasts back to YoY). Direct regional GDP forecasts run on the YoY median series and use the internal label `gdp_yoy_regional` |
| `frequency` | `M` | `Q` | Drives resampling, seasonal period (12 or 4) and covariate alignment |
| `transform` | `none` | `log` | One of `none`, `log` or `yoy_pct`. With `log`, the pipeline then takes `diff()` to model log-growth |
| `weo_indicator` | `PCPIPCH` | `NGDP_RPCH` | IMF WEO DataMapper code for the report's WEO comparison (inflation and real GDP growth respectively). Defaults to `PCPIPCH`. Read by `pipeline.py` |

## `country_target`

`{ISO: float}`. **Official** central-bank inflation targets (CPI), or rough potential growth (GDP).

It's used in two places:
- **Charts:** a dashed reference line labelled "target" on each country chart.
- **Model:** the level the convergence model (`target_ar`) reverts to.

Only list countries with a formal target. Read by `forecast.py` and `report.py`. The older key name
`inflation_target` is still accepted.

As of 2026-10, 14 countries have a target: BRA, CHL, COL, PER, MEX, URY, PRY, GTM, HND, DOM, CRI,
JAM, TTO and GUY. **Nicaragua was removed**: its old 7% value was an approximation from the 5% crawl
era, not a target.

## `implied_anchor` (CPI only)

`{ISO: float}`. The inflation anchor implied by an economy's monetary regime, for countries **without**
a formal target. It feeds the convergence model in the same way as `country_target`, but charts and
tables label it **"implied anchor"**, never "target".

| Countries | Anchor | Why |
|---|---|---|
| ECU, SLV, PAN (dollarised) | 2.0% | Using the US dollar, tradable prices follow US inflation |
| BHS, BLZ, BRB; ATG, DMA, GRD, KNA, LCA, VCT (Eastern Caribbean Currency Union) (all USD pegs) | 2.0% | Fixed to the dollar, so the same logic applies |
| NIC | 3.0% | The Banco Central de Nicaragua anchors prices with the córdoba crawl: **0% since January 2024, kept at 0% for 2026**. Prices follow the crawl plus international inflation, and the BCN projects 2.5–3.5% |

**Caveat:** in small, pegged economies, non-tradable prices don't track US inflation closely, so a 2%
anchor is a looser assumption than an official target. That's why it's a *candidate*. `target_ar`
only enters a country's ensemble if it beats "no change" in the backtest.

Countries with neither a target nor an anchor are ARG, BOL, VEN, HTI, SUR and CUB. They don't get
`target_ar`.

## `exog`

| Key | Value | Meaning |
|---|---|---|
| `exog_data_path` | `data/lac_exog.xlsx` | Covariate workbook (sheet conventions in [DATA.md](DATA.md#lac_exogxlsx-covariates)) |
| `date_col` | `date` | Date column in every sheet |

## `parameters`

| Key | CPI | GDP | Meaning |
|---|---|---|---|
| `lags` | 12 | 8 | Target lags for `linreg`/`random_forest`, and the number of future-covariate lags. Also sets the minimum training length |
| `test` | 12 | 8 | Size of the hold-out tail used **only for covariate selection** (`select_exog` and covariate projection fit on `series[:-test]`). The backtest itself is the rolling origin |
| `horizon` | 21 | 8 | **Fallback only.** It is overridden per country by the dynamic horizon to `forecast_end`, and used only if the series already reaches past `forecast_end` |
| `forecast_end` | `2027-12-01` | *(absent → default `2027-12-01`)* | Common end date for every country's forecast, so regional medians keep the same composition throughout the forecast window |
| `seed` | 0 | 0 | `random_state` for `random_forest` |

The country horizon is the number of steps from the country's last observation to
`forecast_end`, counted in the target's own frequency: months for CPI, quarters for GDP. A CPI
series ending 2026-05 forecasts 19 months. A GDP series ending 2025Q4 forecasts 8 quarters. The
backtest uses that same horizon: up to 5 non-overlapping expanding windows with stride equal to
the horizon (`evaluation.MAX_ORIGINS`).

GDP runs made before 2026-10-14 counted months for quarterly data as well, which tripled the
horizon. See [RUNBOOK.md](RUNBOOK.md#gdp-round).

## `models`

The model names to run, looked up in `models.build_models`:

| Name | darts model | Covariates | Role |
|---|---|---|---|
| `naive_seasonal` | `NaiveSeasonal(K=1)`, a random walk: the latest value carried forward (the name is historical) | none | Benchmark and fallback; never in the ensemble |
| `ao_benchmark` | `AtkesonOhanian` (custom) | none | Benchmark; never in the ensemble |
| `ets` | `ExponentialSmoothing` | none | Candidate |
| `theta` | `Theta` (additive) | none | Candidate |
| `auto_arima` | `AutoARIMA(max_p=3, max_q=3, max_order=5)` | ARIMA-selected subset | Candidate |
| `linreg` | `LinearRegressionModel` | full pruned set | Candidate |
| `random_forest` | `RandomForestModel(400 trees, depth 6)` | full pruned set | Candidate |
| `target_ar` | `TargetConvergence` (custom): AR(1) on the gap to the official target or implied anchor; the forecast closes (1 − φ) of the gap each month | none | Candidate, **CPI countries in `country_target` or `implied_anchor` only**. Its long-run level is the target or anchor rather than an estimated mean |

The eligibility gate decides which candidates enter the ensemble. A model must:
- beat naive;
- not be degenerate (flat-lining);
- not imply sustained deflation;
- not start more than max(2pp, 5× the country's typical monthly change) away from the latest actual.

Excluded models and the reasons are listed in the report's annex E (ARCHITECTURE §3).

To add a model:
1. Register it in `build_models`.
2. Add its name here.

No other wiring is needed.

## Outputs

There are no output switches. Every run writes `<cpi|gdp>_report_<date>.html`, `<cpi|gdp>_forecast_tables_<date>.xlsx`,
`forecasts.xlsx` and `results.pkl` to `diag_dir`.

### `report`

| Key | CPI | GDP | Meaning |
|---|---|---|---|
| `exclude_from_charts` | `[VEN, ARG, CUB, HTI, SUR]` | `[]` | Countries left out of the **cross-country charts** only, such as the countries-vs-IMF chart. They stay in every regional median, in their country detail and in all tables. Their extreme or unreliable forecasts distort the chart scale |
| `low_trust_countries` | `[VEN, ARG, CUB, HTI, SUR]` | `[]` | Always rated **Low** reliability |
| `trust.high_skill`, `trust.high_p`, `trust.medium_skill` | `0.20`, `0.10`, `0.05` | same | Country **High**: the published forecast is ≥ 20% more accurate than the no-change (random-walk) benchmark in the backtest, with DM p < 0.10. **Medium**: at least 5% more accurate otherwise. **Low**: less than 5% better, nothing beats it (the published forecast is then the flat random walk), or the country is on `low_trust_countries` |
| `key_countries` | `[BRA, MEX, COL, CHL, PER, ARG]` | — | Economies always named in the report's summary bullets |
| `trust.region_high_skill`, `trust.region_medium_skill` | `0.20`, `0.05` | same | Region: the bottom-up median's backtest gain over the regional no-change benchmark. Needs `regional_benchmark: true`; otherwise the rating comes from the member ratings |

Fixed layout choices live in `src/report.py`: `REGION_HISTORY_MONTHS = 12` (regional chart)
and `COUNTRY_HISTORY_MONTHS = 24` (country charts). The old `output` block (`html`, `excel`, `pdf`, `save_params`) and `paths.output_dir`
and `paths.artifacts_dir` were removed on 2026-10-14 because nothing read them.
