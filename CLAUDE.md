# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A rolling-origin forecasting pipeline for CEPAL: for each of 33 LAC countries it loads a macro
target series (CPI YoY, or GDP), projects exogenous covariates, backtests a set of `darts` models,
keeps only models that beat a naive (random-walk) benchmark, ensembles the survivors,
and emits an HTML report + Excel dump with regional medians.

**Read [ARCHITECTURE.md](ARCHITECTURE.md) before making non-trivial changes.** It documents the
module map, the ~10 methodology decisions that actually affect the numbers (dynamic horizon, gap
handling, force_naive, covariate ARIMA order, VIF pruning, the eligibility gate, the observed regional median,
etc.), and known warts. That document is the source of truth for *why* the code is shaped the way
it is — don't re-derive it from scratch or contradict it without discussing the tradeoff first.

Human-facing docs are [README.md](README.md) and [docs/](docs/). [docs/CLI.md](docs/CLI.md) covers
every command and flag, [docs/DATA.md](docs/DATA.md) the workbook and sheet conventions,
[docs/CONFIG.md](docs/CONFIG.md) every YAML key, and [docs/RUNBOOK.md](docs/RUNBOOK.md) the monthly
round and troubleshooting. Keep them in sync when you change a CLI flag, a config key or a sheet
convention.
[docs/es/](docs/es/) holds Spanish translations of README, ARCHITECTURE and the four docs;
English is the reference, so update the matching Spanish file in the same change.

## Commands

Full round (refresh every input from its source → forecast → WEO compare → snapshot):

```bash
python run_round.py --config configs/cpi.yaml --dry-run   # preview, writes nothing
python run_round.py --config configs/cpi.yaml
python run_round.py --config configs/gdp.yaml
```

Forecast only, on the data already in `data/`: `python pipeline.py --config configs/cpi.yaml`.
Output goes to `<paths.diag_dir>/<YYYY-MM-DD_HHMM>/`.

Data principle: every forecast input comes from a source via a script in `scripts/`
(DDE-Data-Hub, IMF, CEPALSTAT, FRED, Yahoo). Don't add hand-maintained inputs. Fetchers run
`--existing-only` in routine rounds; adding covariates is an explicit `--adopt-new-covariates`
round. Phillips-curve gap sheets (`data/phillips_curve_inputs.xlsx`) are a separate project and
must not be pipeline inputs. Regional forecasts are the bottom-up median of country forecasts;
`src/regional.py` only benchmarks them against a direct forecast (never replaces them).

**Python environment**: use the base miniconda environment, not any `cepal` env — the latter is
missing `statsforecast`, which `darts.models.AutoARIMA` requires at import/build time.

There is no configured lint, type-check, or automated test suite (`tests/` has only a scratch
notebook). Validate changes by running the pipeline on a small `countries` subset in a copy of the
config, and by inspecting the run's `<cpi|gdp>_report_<date>.html` under `outputs/diagnostics/`.

## Architecture (see ARCHITECTURE.md for full detail)

```text
pipeline.py            loop countries, call the stages, write report
   ├─ src/data.py       load series + exog, transform, project covariates
   ├─ src/models.py     model registry (build_models) + fit_predict + AO benchmark
   ├─ src/evaluation.py rolling-origin backtest → leaderboard (RMSE, skill, DM)
   ├─ src/ensemble.py   final full-series refit, eligibility gate, ensemble, drivers
   ├─ src/global_model.py  one model across all countries, blended into each ensemble (CPI)
   ├─ src/metrics.py    Theil U2, skill score, Diebold-Mariano, bootstrap CI
   ├─ src/forecast.py   forecast_series, shared by countries and the regional benchmark
   ├─ src/output.py     aggregate_regions → bottom-up regional medians
   ├─ src/regional.py   regional benchmark (direct + naive vs bottom-up), md_ check
   └─ src/report.py     HTML report (mostly presentation, low methodology)
passthrough.py         oil / FX pass-through study (CPI): src/passthrough.py + passthrough_report.py
```

`configs/cpi.yaml` / `configs/gdp.yaml` are the single source of truth for countries, regions,
horizon, model list, and `force_naive` — prefer changing behavior there over hardcoding in Python.

Note: this repo also has a sibling data source repo, `DDE-Data-Hub`, referenced by
`scripts/refresh_cpi_from_sources.py`. Treat writes to that repo/its state as outside this repo's
local, reversible scope (see the global permission rules in `~/.claude/CLAUDE.md`).


I will be doing commits manually. Claude should not be included as collaborator.