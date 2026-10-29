# Architecture & Reading Guide

---

## 1. What the pipeline does, in one breath

For each of 33 LAC countries: 
* load cpi yoy series
* build & project exogenous variables (covariates)
* do rolling origin evaluation of different models
* keep the ones that beat the naive (random-walk) benchmark and pass the sanity checks
* forecast to a common horizon
* per region, take the median of the member countries' forecasts (bottom-up). A direct
  forecast of the regional median series is backtested alongside it for reference only.
* create HTML report.

All inputs come from sources: CEPALSTAT + DDE-Data-Hub (CPI), the hub (expectations), IMF / CEPALSTAT
(GDP), and FRED / IMF / Yahoo (covariates). `run_round.py` refreshes them and runs the
forecast in one command.

## 2. Module map (data flow)

```
run_round.py           one command: preflight → refresh/fetch data → pipeline → WEO compare → snapshot
pipeline.py            loop countries, call the stages, regional medians + benchmark, write report
   │
   ├─ src/data.py       load series + exog, transform, project covariates
   ├─ src/forecast.py   forecast_series: horizon → covariates → backtest → ensemble (countries AND regions)
   ├─ src/models.py     model registry (build_models) + fit_predict + the AO benchmark
   ├─ src/evaluation.py rolling-origin backtest → leaderboard (RMSE, skill, DM)
   ├─ src/ensemble.py   final full-series refit, eligibility gate, ensemble, drivers
   ├─ src/global_model.py  one LightGBM across all countries (scaled per series), blended 50/50 into each ensemble
   ├─ src/metrics.py    Theil U2, skill score, Diebold-Mariano, bootstrap CI
   ├─ src/output.py     aggregate_regions → bottom-up regional medians
   ├─ src/regional.py   regional benchmark: direct + naive vs bottom-up backtest, md_ check
   └─ src/report.py     HTML report + Excel (mostly presentation, low methodology)
passthrough.py         oil / exchange-rate pass-through study (CPI), its own report
   ├─ src/passthrough.py        one ARDL per country, shock responses, stability + forecast checks
   └─ src/passthrough_report.py HTML + Excel for it
scripts/               one refresher/fetcher per source; all writes are merge-safe with backups
```

`run_country` ([pipeline.py](pipeline.py)) calls `load_country` → `apply_transform` →
`forecast_series` (`build_future_covariates` → `evaluate_models` → `ensemble`) and returns
a results dict. `main` loops over all countries, then runs `apply_global` (CPI) → `aggregate_regions` →
`add_regional_benchmark` → `add_scenarios` → `build_html_report`.

## 3. The decisions that actually affect the numbers

These are the ~10 places where a non-obvious choice changes results. This is the surface area worth truly understanding — everything else is plumbing.

| Decision | Where | Why it matters |
|---|---|---|
| **Dynamic horizon** — every country forecasts to a common Dec 2027 | [pipeline.py:65](pipeline.py) | Ragged data ends would otherwise make regional medians change composition mid-forecast |
| **Gap handling** — interpolate internal NaNs for *fitting*, keep gappy series for the *median* | [pipeline.py:59](pipeline.py), [ensemble.py:~350](src/ensemble.py) | Models choke on NaN; but the median must stay NaN-excluded to match `md_*` |
| **`force_naive`** — Venezuela forecast with naive only | [pipeline.py:34](pipeline.py) | Hyperinflation can't be modelled; it only ever sits at the median's extreme anyway |
| **Covariates take the target's form** (`exog.price_covariates`, 2026-10-26) | [data.py](src/data.py) `match_target_form` | Price-type covariates enter as the same change the target is: 12-month log change for CPI (YoY), quarterly log change for GDP (q/q). Rates and spreads enter as levels. Before, oil and food entered as one month's change against a 12-month inflation rate, so they almost never mattered |
| **Covariate projection** — ARIMA(1,d,0), ADF chooses d∈{0,1} per series | [data.py](src/data.py) `project_covariate` | Stationary drivers (VIX) mean-revert (d=0); non-stationary ones get d=1. **Only since 2026-10-26:** before, a stale `fit(disp=False)` argument made every projection fail silently and carry the last value forward, so every covariate was held flat over the forecast |
| **Market prices held at their latest level** (`exog.hold_level`, 2026-10-27) | [data.py](src/data.py) `project_held_level` | Oil, food, the dollar index and the exchange rate stay at their latest level in the forecast, and their change is re-derived from it, so a past rise drops out of the 12-month change after a year. This is the usual no-change assumption for prices and exchange rates. Projecting the 12-month change itself with ARIMA assumed the rise continues: oil +41% YoY in Sep 2026 was still +17% in Dec 2027. US CPI inflation, rates, VIX and expectations keep the ARIMA projection |
| **Covariate lags look back** (2026-10-27) | [models.py](src/models.py) `build_models` | `linreg`/`random_forest` use each covariate this period and the previous `lags`−1. In darts, non-negative future-covariate lags are *future* periods: the old `range(lags)` regressed this month's CPI on the next 11 months' covariates, so in the forecast a December 2027 value leaned on covariates projected into late 2028 |
| **No seasonal component in ETS or theta** (2026-10-27) | [models.py](src/models.py) `build_models` | The targets have none (YoY CPI, seasonally adjusted GDP). By default ETS fitted a 12-month season plus an undamped trend (a straight line over the horizon; now damped), and theta searched for a "season" up to half the sample: it found 30–87-month inflation cycles and replayed the last one forward as a calendar pattern (Brazil: a 75-month cycle, 4.2% → 7.9%) |
| **VIF + significance pruning** of covariates | [data.py](src/data.py) `prune_vif`, [ensemble.py](src/ensemble.py) `select_exog` | Drops multicollinear (VIF ≥ 5) and, for AutoARIMA, insignificant (p > 0.10) exog. VIF is computed **with an intercept**; before 2026-10-14 it wasn't, which inflated VIF for any non-zero-mean series, so `cpi_exp` (VIF ~10–16 instead of ~1.5) and often VIX were always dropped |
| **Rolling-origin backtest** — 5 expanding windows, stride = horizon, pooled errors | [evaluation.py](src/evaluation.py) `evaluate_models` | Model selection criterion; non-overlapping windows keep errors ~independent |
| **Ex-ante backtest covariates** (2026-10-27) | [ensemble.py](src/ensemble.py) `origin_covariates`, used by [evaluation.py](src/evaluation.py) and [regional.py](src/regional.py) | At each origin the covariates are rebuilt from data up to that origin: VIF pruning, the significance screen, z-scoring and the ARIMA(1,d,0) projection. Before, every origin used the covariates' **actual** future values (oil, FX over the test window), which flattered every covariate model against naive. Production selection now uses the full series (the old `parameters.test` hold-out is gone) |
| **COVID periods left out of scoring** (`evaluation.exclude_periods`, 2026-10-27) | [evaluation.py](src/evaluation.py) `scored_mask`, [regional.py](src/regional.py) | Excluded periods are still forecast and shown ("incl. COVID" columns) but don't count toward the RMSE that decides beat-naive, ensemble entry and reliability. Principle: leave out what the lockdown shock and its mechanical rebound dominate. GDP: 2020Q1–2021Q4 (2021 YoY rates are measured against the depressed 2020 quarters). CPI: nothing, since LAC inflation wasn't dislocated that way and the 2021–22 surge must count |
| **Diebold-Mariano with the horizon as lag** (2026-10-27) | [metrics.py](src/metrics.py) `diebold_mariano` | Errors along one h-step path are autocorrelated up to lag h−1; the long-run variance now sums those autocovariances (Bartlett weights). Before, every call used h=1, which treated them as independent and made p-values far too small. With ~4–5 independent windows, few gains are now significant |
| **Degeneracy check** — flag tree (random forest) forecasts that collapse to a fixed point; benchmarks and ARIMA/ETS, which legitimately flatten, are not checked (fixed 2026-10-15) | [ensemble.py:11](src/ensemble.py) | RF/tree models exhaust their leaves past `lags` and flatline |
| **Naive benchmark = random walk** (`NaiveSeasonal(K=1)`, 2026-10-15) | [models.py](src/models.py) | The targets have no seasonality (CPI is YoY, GDP is SA growth). The old K=12/4 seasonal naive replayed last year's level, jumping at the origin (JAM 7.9% → 2.1%), and it was both the gate everyone must beat and the fallback forecast. A random walk on YoY is what Atkeson-Ohanian amounts to |
| **Convergence-to-target candidate** `target_ar` (2026-10-15) | [models.py](src/models.py), [forecast.py](src/forecast.py) | AR(1) on (inflation − official target): the only model anchored to policy. Competes in the backtest like any other, so it enters a country's ensemble only if it beats no-change there. Built for CPI countries in `country_target`, or, without a formal target, in `implied_anchor`: dollarised and USD-pegged economies at 2% (US inflation), and NIC at 3% (0% córdoba crawl plus international inflation, the BCN's projection). Anchors are labelled "implied anchor", never "target" |
| **Regional spread band and flat-median note** (2026-10-15) | [report.py](src/report.py) | A median only moves when its middle country moves. When that country has a flat no-change forecast, the regional line is flat (CEN09 was Nicaragua's 3.65%). The chart shows the 25th–75th percentile band of member forecasts, and the summary names the country holding a flat median, so the reader can see it |
| **Origin-jump exclusion**: drop models whose first step is more than max(2pp, 5× typical monthly change) from the latest actual (2026-10-15) | [ensemble.py](src/ensemble.py) | Catches level mis-estimates that still win the backtest because every model's errors were huge (theta: ARG 33.7% → 59.5%, SUR 8.0% → 25.3%) |
| **Sustained-deflation exclusion** — drop models implying 3+ months < −2% | [ensemble.py:35](src/ensemble.py) | Extrapolation breakdown; never observed in LAC |
| **Published CPI forecast = ½ country ensemble + ½ global model** (2026-10-29) | [global_model.py](src/global_model.py), [pipeline.py](pipeline.py) | One LightGBM trained across all countries (each scaled by its own mean/SD, ex-ante covariates, high-inflation countries out of training) borrows strength across short, noisy samples. In the 2026-10-29 experiment (`scripts/experiment_global_model.py`; real-time check, members chosen from earlier windows only) the median country went from 0% to +21% skill vs no-change and every region improved (Caribbean −9% → +18%). Weight fixed at 0.5, not tuned. The country backtest and the regional benchmark are rescored for the blend, so ratings describe what is published. Not applied where no ensemble exists (near-tie / no-change): the global model was worse than no-change for all six of those countries |
| **Eligibility gate** — one rule governs BOTH "best" and ensemble membership: beat naive (entry rule below) + not degenerate + no deflation + no origin jump | [ensemble.py](src/ensemble.py) `ensemble` | So "best" and "ensemble" can never disagree. If nothing qualifies, the closest model within `ensemble.near_tie` (2%) of naive's backtest error is published, rated low (2026-10-29: a flat line isn't a usable forecast and the backtest can't tell them apart); naive only if none is that close |
| **Ensemble entry rule: any model that beats naive, equal weights** | [ensemble.py](src/ensemble.py) `rule_members` | Optional thresholds (`ensemble.min_skill`, `max_gap_to_best`) exist but are off: tested 2026-10-27 with members chosen from earlier windows only, a 10% minimum skill made CPI 5% *less* accurate than naive instead of 6% more, and worsened GDP's typical country. With few windows, selection is noisy and broad averaging wins; estimated weights were rejected for the same reason (CONFIG.md#ensemble) |
| **Observed regional median computed from country data** (replaced the `md_` splice, 2026-10) | [output.py](src/output.py), [regional.py](src/regional.py) | Skipna cross-country median, the same rule as CEPAL's `md_*`. On the working copy's country data it reproduces `md_*` on 99.6–100% of months. `md_*` is now only a check (`md_check` in report/Excel); any gap reflects **country-data vintage** (hub vs working copy), not method |
| **Regional forecast = bottom-up median of country forecasts** (2026-10) | [output.py](src/output.py), [regional.py](src/regional.py) | Coherent with the country numbers in the same report, the same statistic as CEPAL's published median history, robust to VEN/ARG outliers. A direct forecast of the median series and naive are backtested on the same origins as a **benchmark only** (`regional_benchmark`); the published number is never replaced |
| **Oil / FX effects from a dedicated ARDL per country, not the forecast ensemble** (2026-10-28/29) | [passthrough.py](src/passthrough.py) | The ensemble is chosen for accuracy and can't answer "what does a shock do": trees don't extrapolate, univariate members can't see the shock, SARIMAX is same-month only. One linear ARDL in 12-month changes (CPI holds YoY only): inflation lags 1,2,12,13 (12/13 capture the base effect), oil and FX lags 0-12, DXY and VIX as confounders; expectations and food left out as mediators, so the effect is total. Country by country, not pooled. High-inflation countries (mean > `passthrough.max_mean_inflation`) not estimated. Rating: reliable when the effect has the expected sign, is clear of zero, is stable over earlier samples and the shock is within 3 SD of history; the forecast gain is information only (it can fail for a real effect). Regional figures use every country's own estimate, reliable or not (zero if wrong-signed): for most weak countries their own 80% range excludes the typical effect, so borrowing it would contradict their data. Regional figures = published forecasts moved by each country's effect, then the published bottom-up median (`regional_effects`), not the median of effects. The report states only this study's own results |
| **CPI scenarios = the same fitted ensemble re-predicted with one held level stepped** (2026-10-28) | [ensemble.py](src/ensemble.py), [output.py](src/output.py) `add_scenarios` | Oil ±20% and a 1-SD currency depreciation (config `scenarios`) move the held level from the first forecast month; members predict again without refitting, so the delta isolates the covariate channel. Regional deltas are the change in the bottom-up median, so a region whose median country is no-change, or lacks the covariate, shows ~0. FX sized in each country's own SD, so pegs aren't pushed far outside their history. Model sensitivities, not structural pass-through |
| **Region memberships** — from the source's `Cod3reg` codes, validated vs `md_*` | `configs/cpi.yaml` | R01=33, R02=19 (excl. DOM), CAR13=13, SUR10=10 (incl. VEN), etc. |
| **GDP inputs are all seasonally adjusted** | [refresh_gdp_from_sources.py](scripts/refresh_gdp_from_sources.py) | Official SA where the IMF has it, otherwise STL. The old manual file mixed SA and NSA (GTM/JAM/NIC NSA), which the non-seasonal models fit badly |
| **GDP source rules: never shorten a series; two agreeing sources outvote the file** (2026-10-26) | [refresh_gdp_from_sources.py](scripts/refresh_gdp_from_sources.py) | A source that ends before the file is rejected, so a partial response (CEPALSTAT has been truncated since 2026-10-19) can't cut quarters off a series. When every source fails only the correlation check but two of them agree (YoY corr ≥ 0.95), the file is the outlier and is replaced without back-fill (BHS) |
| **Stale countries are skipped** (`max_stale_periods`, GDP 8 quarters) | [pipeline.py](pipeline.py) `_stale_countries` | A model fitted to data years old forecasts mostly the past. Such a country (VCT, data to 2022Q4) is reported as stale and left out of the medians, rather than entering them with an empty or meaningless forecast |
| **Phillips-curve gap sheets are not pipeline inputs** | `data/phillips_curve_inputs.xlsx` | r\*, g, z and the gaps are model outputs or derived series from a separate project. They used to be loaded as CPI covariates for BRA/CHL/COL/MEX/PER |

## 4. Patterns worth learning (named), and where they live

Learning patterns works best when you attach a name to code you already understand. These are real, transferable, and present here:

- **Pipeline / stages** — each module is one stage with a clear input→output contract. Lets you reason about (and test) one stage at a time. The whole repo is this pattern.
- **Config as single source of truth** — `configs/cpi.yaml` drives countries, regions, horizon, model list, `force_naive`. Policy (what to run) is separated from mechanism (how). Change behavior without touching code.
- **Strategy + registry** — `build_models` ([models.py:40](src/models.py)) maps names→model objects; the rest of the code just iterates names. Adding a model touches one function.
- **Adapter** — `AtkesonOhanian` ([models.py:15](src/models.py)) wraps a custom benchmark in darts' `LocalForecastingModel` interface so it drops into the same loop as everything else.
- **Guard clauses / early-continue** — the model loop bails per-model (`if degenerate: continue`) instead of nesting. Keeps the happy path flat.
- **Fail-soft / graceful degradation** — per-country `try/except` in `__main__` so one country can't kill the run; default-initialized returns so an all-fail country degrades instead of crashing.
- **Fitting-view vs display-view separation** — the gap fix ([pipeline.py:59](pipeline.py)) keeps two versions of a series: interpolated for the model, original for the median. Recognizing when "the model's view" ≠ "the presentation's view" is a genuinely useful instinct.
- **Vintage-aware splice** — the CPI and GDP refreshers take recent periods from the live source and keep or chain-link older history ([refresh_cpi_from_sources.py](scripts/refresh_cpi_from_sources.py), [refresh_gdp_from_sources.py](scripts/refresh_gdp_from_sources.py)). A general move: authoritative source for what you have, a controlled rule for where vintages disagree.
- **Same evaluation for competing designs** — bottom-up and direct regional forecasts are judged on identical origins, horizons and actuals ([regional.py](src/regional.py)). When you choose between two architectures, compare them on the same test.
- **Pure functions** — `apply_transform`, `reconstruct_levels`, everything in `metrics.py` are input→output with no side effects. Easy to test, easy to trust.

## 5. Warts — learn the lesson, don't copy the code

This is research-grade code, not a paragon. Recognizing the rough edges is itself skill-building:

- **Swallowed exceptions** — `fit_predict` returns the exception instead of raising, and callers used to skip silently. This hid the NaN-gap bug for a while: everything "ran," nothing worked. The same pattern in `project_covariate` hid, until 2026-10-26, that no covariate projection had ever worked. Since 2026-10-27 every skip prints why (`[backtest]`, `[regional backtest]`, `[fit-failed]`, `[projection failed]`). Lesson: log *why* you skipped, don't fail silently.
- **Scoring with information the forecaster didn't have** — until 2026-10-27 the backtest handed covariate models the actual future path of oil, FX and the rest, while the published forecast uses projections. A backtest must only use what was knowable at each origin, including the selection steps. Lesson: when a backtest flatters a model, check what it was allowed to see.
- **Loop-local initialization** — `annual_df`/`history` used to be assigned only inside the model loop, so an all-fail country hit `UnboundLocalError` at return. Lesson: initialize before the loop.
- **Giant f-string HTML** — `report.py` builds ~900 lines of markup with string concatenation. It works but is painful to change; a real app uses a template engine (Jinja2). Lesson: string-building HTML is a smell past a certain size.
- **`print` as logging** — fine for a research pipeline you watch live, but there's no level control or structure. The `logging` module would let you dial verbosity.
- **Long functions** — `ensemble` and `aggregate_regions` each do several jobs. They'd be clearer split into named steps.

## 6. Learn by doing (highest learning-per-hour)

Reading teaches recognition; changing teaches understanding. Safe, high-signal exercises, roughly increasing in difficulty:

1. **Trace one country by hand.** Add `print`s (or a debugger breakpoint) in `run_country` and watch a single country flow through the stages. Nothing teaches the architecture faster.
2. **Add a leaderboard metric** (e.g. MASE) — implement in `metrics.py`, wire through `evaluate_models`, surface in the report. Small, touches three layers, forces you to follow the data.
3. **Add a model** to `build_models` + the config `models` list. Watch it appear in the backtest, the eligibility gate, and the report with zero other changes — that's the payoff of the registry pattern.
4. **Write tests** for the pure functions (`apply_transform`, `reconstruct_levels`, `theil_u2`, `_rolling_origins`). You'll discover their exact contracts, and get a safety net for later.
5. **Refactor one wart** (pair with me): replace the swallowed exception with a logged skip, or split `aggregate_regions` into named helpers. Refactoring known-working code is the safest way to build judgment.

> Tip: `git diff` after any change, and keep runs reproducible. The methodology decisions in §3 are the ones to be able to *defend*; the patterns in §4 are the ones to be able to *reuse* elsewhere.
