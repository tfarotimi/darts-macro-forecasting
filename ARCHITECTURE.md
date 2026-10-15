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
   ├─ src/metrics.py    Theil U2, skill score, Diebold-Mariano, bootstrap CI
   ├─ src/output.py     aggregate_regions → bottom-up regional medians
   ├─ src/regional.py   regional benchmark: direct + naive vs bottom-up backtest, md_ check
   └─ src/report.py     HTML report + Excel (mostly presentation, low methodology)
scripts/               one refresher/fetcher per source; all writes are merge-safe with backups
```

`run_country` ([pipeline.py](pipeline.py)) calls `load_country` → `apply_transform` →
`forecast_series` (`build_future_covariates` → `evaluate_models` → `ensemble`) and returns
a results dict. `main` loops over all countries, then runs `aggregate_regions` →
`add_regional_benchmark` → `build_html_report`.

## 3. The decisions that actually affect the numbers

These are the ~10 places where a non-obvious choice changes results. This is the surface area worth truly understanding — everything else is plumbing.

| Decision | Where | Why it matters |
|---|---|---|
| **Dynamic horizon** — every country forecasts to a common Dec 2027 | [pipeline.py:65](pipeline.py) | Ragged data ends would otherwise make regional medians change composition mid-forecast |
| **Gap handling** — interpolate internal NaNs for *fitting*, keep gappy series for the *median* | [pipeline.py:59](pipeline.py), [ensemble.py:~350](src/ensemble.py) | Models choke on NaN; but the median must stay NaN-excluded to match `md_*` |
| **`force_naive`** — Venezuela forecast with naive only | [pipeline.py:34](pipeline.py) | Hyperinflation can't be modelled; it only ever sits at the median's extreme anyway |
| **Covariate projection** — ARIMA(1,d,0), ADF chooses d∈{0,1} per series | [data.py:222](src/data.py) | Stationary drivers (VIX) mean-revert (d=0); non-stationary (oil, FX) get d=1 |
| **VIF + significance pruning** of covariates | [data.py](src/data.py) `prune_vif`, [ensemble.py](src/ensemble.py) `select_exog` | Drops multicollinear (VIF ≥ 5) and, for AutoARIMA, insignificant (p > 0.10) exog. VIF is computed **with an intercept**; before 2026-10-14 it wasn't, which inflated VIF for any non-zero-mean series, so `cpi_exp` (VIF ~10–16 instead of ~1.5) and often VIX were always dropped |
| **Rolling-origin backtest** — 5 expanding windows, stride = horizon, pooled errors | [evaluation.py:14](src/evaluation.py), [evaluation.py:76](src/evaluation.py) | Model selection criterion; non-overlapping windows keep errors ~independent |
| **Degeneracy check** — flag tree (random forest) forecasts that collapse to a fixed point; benchmarks and ARIMA/ETS, which legitimately flatten, are not checked (fixed 2026-10-15) | [ensemble.py:11](src/ensemble.py) | RF/tree models exhaust their leaves past `lags` and flatline |
| **Naive benchmark = random walk** (`NaiveSeasonal(K=1)`, 2026-10-15) | [models.py](src/models.py) | The targets have no seasonality (CPI is YoY, GDP is SA growth). The old K=12/4 seasonal naive replayed last year's level, jumping at the origin (JAM 7.9% → 2.1%), and it was both the gate everyone must beat and the fallback forecast. A random walk on YoY is what Atkeson-Ohanian amounts to |
| **Convergence-to-target candidate** `target_ar` (2026-10-15) | [models.py](src/models.py), [forecast.py](src/forecast.py) | AR(1) on (inflation − official target): the only model anchored to policy. Competes in the backtest like any other, so it enters a country's ensemble only if it beats no-change there. Built for CPI countries in `country_target`, or, without a formal target, in `implied_anchor`: dollarised and USD-pegged economies at 2% (US inflation), and NIC at 3% (0% córdoba crawl plus international inflation, the BCN's projection). Anchors are labelled "implied anchor", never "target" |
| **Regional spread band and flat-median note** (2026-10-15) | [report.py](src/report.py) | A median only moves when its middle country moves. When that country has a flat no-change forecast, the regional line is flat (CEN09 was Nicaragua's 3.65%). The chart shows the 25th–75th percentile band of member forecasts, and the summary names the country holding a flat median, so the reader can see it |
| **Origin-jump exclusion**: drop models whose first step is more than max(2pp, 5× typical monthly change) from the latest actual (2026-10-15) | [ensemble.py](src/ensemble.py) | Catches level mis-estimates that still win the backtest because every model's errors were huge (theta: ARG 33.7% → 59.5%, SUR 8.0% → 25.3%) |
| **Sustained-deflation exclusion** — drop models implying 3+ months < −2% | [ensemble.py:35](src/ensemble.py) | Extrapolation breakdown; never observed in LAC |
| **Eligibility gate** — one rule (beat naive + not degenerate + not deflation) governs BOTH "best" and ensemble membership | [ensemble.py:378](src/ensemble.py) | So "best" and "ensemble" can never disagree; falls back to naive if nothing qualifies |
| **Observed regional median computed from country data** (replaced the `md_` splice, 2026-10) | [output.py](src/output.py), [regional.py](src/regional.py) | Skipna cross-country median, the same rule as CEPAL's `md_*`. On the working copy's country data it reproduces `md_*` on 99.6–100% of months. `md_*` is now only a check (`md_check` in report/Excel); any gap reflects **country-data vintage** (hub vs working copy), not method |
| **Regional forecast = bottom-up median of country forecasts** (2026-10) | [output.py](src/output.py), [regional.py](src/regional.py) | Coherent with the country numbers in the same report, the same statistic as CEPAL's published median history, robust to VEN/ARG outliers. A direct forecast of the median series and naive are backtested on the same origins as a **benchmark only** (`regional_benchmark`); the published number is never replaced |
| **Region memberships** — from the source's `Cod3reg` codes, validated vs `md_*` | `configs/cpi.yaml` | R01=33, R02=19 (excl. DOM), CAR13=13, SUR10=10 (incl. VEN), etc. |
| **GDP inputs are all seasonally adjusted** | [refresh_gdp_from_sources.py](scripts/refresh_gdp_from_sources.py) | Official SA where the IMF has it, otherwise STL. The old manual file mixed SA and NSA (GTM/JAM/NIC NSA), which the non-seasonal models fit badly |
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

- **Swallowed exceptions** — the model loop silently `continue`s on any error ([ensemble.py:326](src/ensemble.py)). This hid the NaN-gap bug for a while: everything "ran," nothing worked. Lesson: log *why* you skipped, don't fail silently.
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
