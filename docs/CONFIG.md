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

`BOL` was added on 2026-10-29. After its 2025 spike (4% → 25% → 5% YoY), no model beat no-change,
and the near-tie fallback (auto_arima) turned the one-off July 2026 base-effect drop into a +2.6pp
jump in July 2027. That jump lifted the South America median by about 0.5pp at end-2027. Unlike VEN,
BOL can sit at the median, so its no-change value (latest YoY, held flat) does count. Revisit once
a year of post-crisis data is in. `force_naive` countries are also skipped by `passthrough.py`.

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

### `passthrough`

Read only by `passthrough.py` (the oil / exchange-rate pass-through study); the forecast ignores it.

| Key | Default | Meaning |
|---|---|---|
| `max_mean_inflation` | `10.0` | Countries whose average YoY inflation over the estimation sample is above this are not estimated (today ARG, CUB, HTI, SUR). Pass-through rises with the inflation level itself, so one fixed coefficient can't describe them; their estimates were unstable or exploded |
| `fx_regime` | ECU/SLV/PAN dollarised, ECCU + BHS/BRB/BLZ/TTO/GUY fixed peg, HND/NIC crawling peg, GTM tightly managed | Labels only, for the report's tables: the regime of each currency the depreciation shock leaves out. Which currencies are left out is decided by the data (shock > 3 SD of the currency's own 12-month changes, or SD < 2pp); unlisted ones show "no exchange-rate data" |

An estimate is **reliable** when it passes four checks, constants in `src/passthrough.py`: the
expected direction, p < 0.10 with the year-1 band excluding zero, the same direction in samples
ending 2-8 years earlier, and a shock of at most 3 SD of the variable's own 12-month changes.
Whether adding the variable improved past forecasts is reported as extra information only.

### `scenarios`

**Off since 2026-10-28** (commented out in `configs/cpi.yaml`): the ensemble's response
to a shock is diluted by members without covariates, so oil and exchange-rate effects are
estimated by `passthrough.py` instead ([CLI.md](CLI.md#passthroughpy)). What follows describes
the key if re-enabled.

`scenarios` is a top-level key (CPI only; GDP ignores it). Each entry reruns the headline
forecast with one held-level covariate (`exog.hold_level`) moved from the first forecast month
on, and the report's annex F shows how much the published figures would change:

```yaml
scenarios:
  oil_up:   {label: "Oil +20%", shift: {POILBREUSDM: 20}}
  oil_down: {label: "Oil -20%", shift: {POILBREUSDM: -20}}
  fx_dep:   {label: "Currency depreciation (1 SD)", shift_sd: {er_yoy: 1.0}}
```

- `shift`: percent move of the covariate's level (`+20` = 20% above its latest value).
- `shift_sd`: N standard deviations of the covariate's 12-month change in that country, over
  the series window (`data.scenario_shocks`). For exchange rates this gives each currency its own
  typical move, so pegs barely move. Rates are national currency per USD, so positive = depreciation.
- Only `hold_level` covariates can be shocked; the others are ARIMA projections with no level.

The level step makes the 12-month change jump for a year and then drop back, so effects peak in
the first year. The final models are not refitted: the members of each country's ensemble predict
again with the shocked covariates, with equal weights as before. Countries whose headline is the
no-change forecast, or whose models didn't select the shocked covariate, keep their baseline path.
Regional figures are the bottom-up median rebuilt from the scenario paths
(`output.add_scenarios`), shown as the change from the published median. Oil ±20% is about
0.6 SD of Brent's 12-month log change. Remove the key to skip scenarios; they cost only one
extra prediction per ensemble member.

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
| `weo_eop_indicator` | `PCPIEPCH` | — | IMF WEO December-on-December inflation, drawn as points at each December on the regional charts (directly comparable with the monthly forecast). Without it the charts show `weo_indicator` as an annual step. Read by `pipeline.py` and `scripts/rebuild_report.py` |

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
| `price_covariates` | `[POILBREUSDM, PFOODINDEXM, DXY, METALS, COPPER, US_CPI, PALLFNFINDEXM]` | Covariates put in the target's form from their raw levels: 12-month log change for CPI, quarterly log change for GDP. Every other covariate enters as a level. Listing a covariate that doesn't exist is harmless. Remove the key to use the pre-transformed sheets. See [DATA.md](DATA.md#lac_exogxlsx-covariates). Read by `data.load_global_exog`, `data.load_country_exog` |
| `hold_level` | CPI `[POILBREUSDM, PFOODINDEXM, DXY, METALS, COPPER, PALLFNFINDEXM, er_yoy]`; GDP the same with `er_qoq` | Covariates held at their latest LEVEL in the forecast, with their change re-derived from it (no-change assumption for market prices and exchange rates). The rest are projected with ARIMA(1,d,0). Without the key every covariate uses ARIMA. Read by `data.held_level_inputs` |

## `parameters`

| Key | CPI | GDP | Meaning |
|---|---|---|---|
| `lags` | 12 | 8 | Target lags for `linreg`/`random_forest`, and their covariate lags: this period and the previous `lags`−1. Also sets the minimum training length |
| `horizon` | 21 | 8 | **Fallback only.** It is overridden per country by the dynamic horizon to `forecast_end`, and used only if the series already reaches past `forecast_end` |
| `forecast_end` | `2027-12-01` | *(absent → default `2027-12-01`)* | Common end date for every country's forecast, so regional medians keep the same composition throughout the forecast window |
| `seed` | 0 | 0 | `random_state` for `random_forest` |
| `max_stale_periods` | *(absent: no check)* | 8 | Skip any country whose last observation is more than this many periods behind the newest country's. It is reported as **stale** (console, round summary and report header), not as failed, and is left out of every regional median. GDP: VCT, whose data ends 2022Q4. Read by `pipeline.py` |

The country horizon is the number of steps from the country's last observation to
`forecast_end`, counted in the target's own frequency: months for CPI, quarters for GDP. A CPI
series ending 2026-05 forecasts 19 months. A GDP series ending 2025Q4 forecasts 8 quarters. The
backtest uses that same horizon: up to 5 non-overlapping expanding windows with stride equal to
the horizon (`evaluation.MAX_ORIGINS`). At each origin the covariates are rebuilt from the data
available then (ARCHITECTURE §3, "Ex-ante backtest covariates").

`parameters.test` was removed on 2026-10-27. It held back the last 12 (CPI) or 8 (GDP) periods
from covariate selection, a leftover of a fixed train/test split; selection now uses the full series
in production and the origin's data in the backtest. An old config that still has it runs unchanged.

GDP runs made before 2026-10-14 counted months for quarterly data as well, which tripled the
horizon. See [RUNBOOK.md](RUNBOOK.md#comparing-with-older-runs).

## `evaluation`

| Key | CPI | GDP | Meaning |
|---|---|---|---|
| `exclude_periods` | `[]` | `[["2020-01-01", "2021-12-31"]]` | List of `[start, end]` date ranges left out of backtest **scoring**. Those periods are still forecast and shown in the report's "incl. COVID" columns and the Excel `*_incl_2020_21` columns, but they don't count toward the RMSE, skill and DM test that decide beat-naive, ensemble entry and reliability, for countries and regions alike. Read by `evaluation.scored_mask` |

The principle: leave out the periods the COVID lockdown shock and its mechanical rebound dominate.
No model could have forecast them, and squared errors that large would decide the rankings on
their own. For GDP that is 2020Q1–2021Q4: the 2020 collapse, then 2021 year-on-year rates measured
against the depressed 2020 quarters (Chile 2021Q3 about +17%). LAC CPI inflation wasn't dislocated
that way: its 2020–21 months were among the easiest to forecast, and the 2021–22 surge is a real
inflation episode the models must be judged on, so nothing is excluded for CPI.

## `ensemble`

**Only `near_tie` is set** (both configs, `0.02`). Otherwise any model with a lower backtest RMSE
than naive joins the ensemble, however small the margin, and members are averaged with equal weights.

| Key | Default | Meaning |
|---|---|---|
| `min_skill` | 0 | A model joins only if its backtest RMSE is at least this much below naive's (0.10: RMSE ≤ 0.9 × naive) |
| `max_gap_to_best` | none | …and within this much of the best model's RMSE (0.25: RMSE ≤ 1.25 × best) |
| `near_tie` | 0 (off); set to `0.02` | Only when **no** model beats naive: the closest model whose backtest RMSE is within this share of naive's (0.02: ≤ 1.02 × naive) and that passes the forecast checks is published instead of a flat no-change line, rated low reliability. Added 2026-10-29: five of the six no-change CPI countries had a model at 1.00-1.01 × naive. Read by `ensemble.ensemble` |

Why it's off: the thresholds were meant to stop a near-naive model diluting a clearly better one
(CPI Chile, 2026-10-26: AutoARIMA alone 2.28pp, averaged 3.09pp). Tested on 2026-10-27 the honest
way, choosing members in each backtest window from the earlier windows only, they did worse. CPI
(29 countries, without ARG, VEN, HTI, SUR): the old rule was 6% more accurate than naive, with
`min_skill: 0.10, max_gap_to_best: 0.25` 5% less accurate. GDP: about the same on average (25%
vs 27% better than naive) but a worse typical country (median error 2.73 vs 3.02pp). With few
windows, selection is noisy and broad equal-weight averaging wins (the "forecast combination
puzzle"). Estimated weights were rejected for the same reason. Read by `ensemble.rule_members`.

## `global_model`

CPI only (`gdp.yaml` sets `enabled: false`; only CPI was tested). One LightGBM trained across all
countries at once (`src/global_model.py`), each country's series scaled by its own mean and SD.
Where a country's headline is an ensemble, the published forecast becomes
`weight × global + (1 − weight) × ensemble`, and its backtest (RMSE, skill, DM) and the regional
benchmark are rescored for that blend. Countries on the near-tie model or no-change, and those in
`exclude`, keep their forecast.

| Key | CPI | Meaning |
|---|---|---|
| `enabled` | `true` | Turns the global stage on |
| `weight` | `0.5` | Share of the global model in the published forecast. Fixed beforehand, not tuned |
| `exclude` | `[VEN, ARG, CUB, HTI, SUR]` | Left out of training (high or hyperinflation would dominate the pooled fit) and never blended |
| `covariates` | `[POILBREUSDM, PFOODINDEXM, DXY, FEDFUNDS, VIX, er_yoy]` | One fixed set for every country (a pooled model needs the same inputs), built ex-ante; a column a country lacks is zero |

Evidence (2026-10-29, `scripts/experiment_global_model.py`, real-time check): median country 0% →
+21% more accurate than no-change; every region improved, the Caribbean from −9% to +18%. The
global model alone was worse than no-change for all six no-change countries, hence the exclusion.

## `models`

The model names to run, looked up in `models.build_models`:

| Name | darts model | Covariates | Role |
|---|---|---|---|
| `naive_seasonal` | `NaiveSeasonal(K=1)`, a random walk: the latest value carried forward (the name is historical) | none | Benchmark and fallback; never in the ensemble |
| `ao_benchmark` | `AtkesonOhanian` (custom) | none | Benchmark; never in the ensemble |
| `ets` | `ExponentialSmoothing`, damped additive trend, no season | none | Candidate |
| `theta` | `Theta`, no season | none | Candidate |
| `auto_arima` | `AutoARIMA(max_p=3, max_q=3, max_order=5)` | ARIMA-selected subset | Candidate |
| `linreg` | `LinearRegressionModel` | full pruned set | Candidate |
| `random_forest` | `RandomForestModel(400 trees, depth 6)` | full pruned set | Candidate |
| `target_ar` | `TargetConvergence` (custom): AR(1) on the gap to the official target or implied anchor; the forecast closes (1 − φ) of the gap each month | none | Candidate, **CPI countries in `country_target` or `implied_anchor` only**. Its long-run level is the target or anchor rather than an estimated mean |

The eligibility gate decides which candidates enter the ensemble. A model must:
- beat naive in the backtest (or the stricter [`ensemble`](#ensemble) rule, if set);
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
| `exclude_from_charts` | `[VEN, ARG, CUB, HTI, SUR]` | `[JAM, LCA]` | Countries left out of the **cross-country charts** only: the countries-vs-IMF chart and the shaded band (middle half of member countries) on the regional charts. Each chart says so inside the image, so the note survives copying. They stay in every regional median, in their country detail and in all tables. Their extreme or unreliable forecasts distort the chart scale |
| `low_trust_countries` | `[VEN, ARG, CUB, HTI, SUR]` | `[JAM, LCA]` | Always rated **Low** reliability. GDP: JAM keeps an old unadjusted manual series that no source confirms; LCA's source shows 2025 growth near −3% against the IMF's +1–2% |
| `trust.high_skill`, `trust.high_p`, `trust.medium_skill` | `0.20`, `0.10`, `0.05` | same | Country **High**: the published forecast is ≥ 20% more accurate than the no-change (random-walk) benchmark in the backtest, with DM p < 0.10. **Medium**: at least 5% more accurate otherwise. **Low**: less than 5% better, nothing beats it (the published forecast is then the flat random walk), or the country is on `low_trust_countries` |
| `key_countries` | `[BRA, MEX, COL, CHL, PER, ARG]` | — | Economies always named in the report's summary bullets |
| `trust.region_high_skill`, `trust.region_medium_skill` | `0.20`, `0.05` | same | Region: the bottom-up median's backtest gain over the regional no-change benchmark. Needs `regional_benchmark: true`; otherwise the rating comes from the member ratings |

Fixed layout choices live in `src/report.py`: `REGION_HISTORY_MONTHS = 12` (regional chart)
and `COUNTRY_HISTORY_MONTHS = 24` (country charts). The old `output` block (`html`, `excel`, `pdf`, `save_params`) and `paths.output_dir`
and `paths.artifacts_dir` were removed on 2026-10-14 because nothing read them.
