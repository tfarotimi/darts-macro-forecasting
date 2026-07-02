# Architecture & Reading Guide

---

## 1. What the pipeline does, in one breath

For each of 33 LAC countries: 
* load cpi yoy series
* build & project exogenous variables (covariates)
* do rolling origin evaluation of different models
* keep the ones that beat naive seasonal benchmark
* forecast to a common horizon
* calculate median of countries per region and sub-region
* create HTML report.

## 2. Module map (data flow)

```
pipeline.py            loop countries, call the stages, write report
   │
   ├─ src/data.py       load series + exog, transform, project covariates
   ├─ src/models.py     model registry (build_models) + fit_predict + the AO benchmark
   ├─ src/evaluation.py rolling-origin backtest → leaderboard (RMSE, skill, DM)
   ├─ src/ensemble.py   final full-series refit, eligibility gate, ensemble, drivers
   ├─ src/metrics.py    Theil U2, skill score, Diebold-Mariano, bootstrap CI
   ├─ src/output.py     aggregate_regions → regional medians (+ md_ splice)
   └─ src/report.py     HTML report (mostly presentation, low methodology)
```

`run_country` ([pipeline.py:14](pipeline.py)) calls `load_country` → `apply_transform` → `build_future_covariates` → `evaluate_models` → `ensemble`, and returns a results dict. `__main__` loops all countries, then `aggregate_regions` → `build_html_report`.

## 3. The decisions that actually affect the numbers

These are the ~10 places where a non-obvious choice changes results. This is the surface area worth truly understanding — everything else is plumbing.

| Decision | Where | Why it matters |
|---|---|---|
| **Dynamic horizon** — every country forecasts to a common Dec 2027 | [pipeline.py:65](pipeline.py) | Ragged data ends would otherwise make regional medians change composition mid-forecast |
| **Gap handling** — interpolate internal NaNs for *fitting*, keep gappy series for the *median* | [pipeline.py:59](pipeline.py), [ensemble.py:~350](src/ensemble.py) | Models choke on NaN; but the median must stay NaN-excluded to match `md_*` |
| **`force_naive`** — Venezuela forecast with naive only | [pipeline.py:34](pipeline.py) | Hyperinflation can't be modelled; it only ever sits at the median's extreme anyway |
| **Covariate projection** — ARIMA(1,d,0), ADF chooses d∈{0,1} per series | [data.py:222](src/data.py) | Stationary drivers (VIX) mean-revert (d=0); non-stationary (oil, FX) get d=1 |
| **VIF + significance pruning** of covariates | [data.py:183](src/data.py), [ensemble.py:140](src/ensemble.py) | Drops multicollinear / uninformative exog before fitting |
| **Rolling-origin backtest** — 5 expanding windows, stride = horizon, pooled errors | [evaluation.py:14](src/evaluation.py), [evaluation.py:76](src/evaluation.py) | Model selection criterion; non-overlapping windows keep errors ~independent |
| **Degeneracy check** — flag tree forecasts that collapse to a fixed point | [ensemble.py:11](src/ensemble.py) | RF/tree models exhaust their leaves past `lags` and flatline |
| **Sustained-deflation exclusion** — drop models implying 3+ months < −2% | [ensemble.py:35](src/ensemble.py) | Extrapolation breakdown; never observed in LAC |
| **Eligibility gate** — one rule (beat naive + not degenerate + not deflation) governs BOTH "best" and ensemble membership | [ensemble.py:378](src/ensemble.py) | So "best" and "ensemble" can never disagree; falls back to naive if nothing qualifies |
| **`md_` splice** — observed regional line = CEPAL's published `md_<region>` verbatim, forecast spliced on after | [output.py:169](src/output.py) | Pins history to the source of truth; no live-recompute vintage drift |
| **Region memberships** — from the source's `Cod3reg` codes, validated vs `md_*` | `configs/cpi.yaml` | R01=33, R02=19 (excl. DOM), CAR13=13, SUR10=10 (incl. VEN), etc. |

## 4. Patterns worth learning (named), and where they live

Learning patterns works best when you attach a name to code you already understand. These are real, transferable, and present here:

- **Pipeline / stages** — each module is one stage with a clear input→output contract. Lets you reason about (and test) one stage at a time. The whole repo is this pattern.
- **Config as single source of truth** — `configs/cpi.yaml` drives countries, regions, horizon, model list, `force_naive`. Policy (what to run) is separated from mechanism (how). Change behavior without touching code.
- **Strategy + registry** — `build_models` ([models.py:40](src/models.py)) maps names→model objects; the rest of the code just iterates names. Adding a model touches one function.
- **Adapter** — `AtkesonOhanian` ([models.py:15](src/models.py)) wraps a custom benchmark in darts' `LocalForecastingModel` interface so it drops into the same loop as everything else.
- **Guard clauses / early-continue** — the model loop bails per-model (`if degenerate: continue`) instead of nesting. Keeps the happy path flat.
- **Fail-soft / graceful degradation** — per-country `try/except` in `__main__` so one country can't kill the run; default-initialized returns so an all-fail country degrades instead of crashing.
- **Fitting-view vs display-view separation** — the gap fix ([pipeline.py:59](pipeline.py)) keeps two versions of a series: interpolated for the model, original for the median. Recognizing when "the model's view" ≠ "the presentation's view" is a genuinely useful instinct.
- **Override / splice** — `md_` published history + computed forecast ([output.py:169](src/output.py)). A general move: authoritative source for what you have, computed for what you don't.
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
