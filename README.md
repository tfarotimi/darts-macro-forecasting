# darts-macro-forecasting

Rolling-origin forecasting pipeline for CEPAL's Latin America & Caribbean macro panel. For each
country (33 for CPI, 29 for GDP) it:

1. loads the target series (CPI YoY monthly, or real GDP quarterly),
2. loads and projects exogenous covariates (global + country-specific),
3. backtests a suite of [`darts`](https://unit8co.github.io/darts/) models over 5 expanding windows,
4. keeps only models that beat a naive (random-walk) benchmark and pass sanity checks,
5. ensembles the survivors and forecasts every country to a common end date (Dec 2027 for CPI),
6. for each region (R01, R02, SUR10, CEN09, CEN10, CAR13, R07), takes the **median of the
   member countries' forecasts** (bottom-up). A direct forecast of the regional series is
   backtested alongside it, for reference only,
7. writes an HTML report and an Excel dump.

Every input is refreshed from its source (DDE-Data-Hub, IMF, CEPALSTAT, FRED, Yahoo
Finance) by one command, `run_round.py`.

![Pipeline diagram](darts_forecast_pipeline.svg)

*(Diagram generated June 2026 from `darts_forecast_pipeline.gv`; see [ARCHITECTURE.md](ARCHITECTURE.md)
for the authoritative module map.)*

## Setup

Use the **base miniconda environment**. The `cepal` conda env is missing `statsforecast`, which
`darts.models.AutoARIMA` needs, and the run fails at model-build time with an `ImportError`.

```bash
pip install -r requirements.txt
```

Versions in `requirements.txt` are pinned to the environment the pipeline was verified on (July 2026).
`pandas-datareader` and `yfinance` are only needed by the `scripts/fetch_*.py` data fetchers.

Some data scripts read from the sibling **DDE-Data-Hub** repo, expected at
`C:/DS_ML/CEPAL/DDE-Data-Hub`. On another machine, set `DDE_HUB_ROOT` to point at your checkout.

## Quickstart: one command per round

Run from the repo root (all paths in the configs are relative to it). Preview first:

```bash
python run_round.py --config configs/cpi.yaml --dry-run
```

Then run the round for real:

```bash
python run_round.py --config configs/cpi.yaml
```

```bash
python run_round.py --config configs/gdp.yaml
```

A round runs these steps:
1. **Preflight checks:** no input workbook open in Excel.
   For CPI, the round then refreshes the **DDE-Data-Hub** caches itself, only if they're stale
   (no wasted Alphacast downloads), and never sends email. There's nothing to run in the hub
   first.
2. **Refresh every input from its source:** CPI from CEPALSTAT (history) + the hub (recent
   months), or GDP from IMF/CEPALSTAT;
   expectations, exchange rates, and global and country covariates.
3. **Forecast.**
4. **Compare against the IMF WEO** (CPI only).
5. **Snapshot:** the exact input workbooks and a `manifest.json` go into the run folder.

If an essential step fails, such as the target refresh or a stale hub cache, the round stops
before forecasting.

The covariate fetchers only refresh columns already in `data/lac_exog.xlsx`. Pass
`--adopt-new-covariates` to let them add new ones; that is a deliberate model-input change. Use
`--skip-data` to forecast on the data already in `data/`. All flags are in
[docs/CLI.md](docs/CLI.md).

Each round writes `<diag_dir>/<YYYY-MM-DD_HHMM>/`:

| File | Contents |
|---|---|
| `<cpi|gdp>_report_<date>.html` | The report, in reading order: a five-bullet summary (computed from the results, no AI text; it flags any region whose median is held flat by one country), key regional figures with reliability ratings, regional charts, one panel per region on its own scale, tinted by reliability (12 months of history plus forecast, with the middle half of member countries shaded and the IMF WEO December figure for each forecast year as grey circles), the regional forecast table, collapsed (Copy for Excel / Download CSV), countries vs IMF, collapsible country details, and a collapsed **annex** with the figures table, drivers, benchmark, method, model diagnostics and (CPI) oil and exchange-rate scenarios |
| `<cpi|gdp>_forecast_tables_<date>.xlsx` | **The numbers for analysis**, in clean formatted sheets: regional annual, regional monthly (forecast only), country annual (with IMF and gaps), country monthly, notes |
| `forecasts.xlsx` | Raw technical dump: every model's forecasts, the leaderboard, diagnostics, `regional_benchmark`, `regional_lines`, `scenarios` (CPI) |
| `results.pkl` | Saved results, so the report can be rebuilt without re-forecasting (`python scripts/rebuild_report.py <run folder>`) |
| `weo_comparison.html` | Our forecast vs IMF WEO scatter (CPI) |
| `inputs/`, `manifest.json`, `round.log` | Exact inputs, git commit, input checksums, step statuses, full console log |

Runs go to `outputs/diagnostics/cpi/` and `outputs/diagnostics/gdp/` (`paths.diag_dir`). The date in the file names is the run date.
`python pipeline.py --config …` still works to forecast only.

A full CPI round takes a while: 7 models × 5 windows × 33 countries, plus the regional benchmark
(`regional_benchmark: false` skips it). While testing a change, run a small country subset instead (see
[docs/CONFIG.md](docs/CONFIG.md#running-a-subset)). The pre-share checks are in
[docs/RUNBOOK.md](docs/RUNBOOK.md).

## Repo layout

```text
run_round.py             ONE COMMAND: preflight -> refresh all data -> forecast -> WEO compare -> snapshot
pipeline.py              forecast only: loops countries, regional medians + benchmark, writes report + Excel
passthrough.py           oil / exchange-rate pass-through to CPI, one ARDL per country, its own report
configs/
  cpi.yaml               CPI run: 33 countries, monthly, horizon to 2027-12
  gdp.yaml               GDP run: 29 countries, quarterly, log-diff target
src/
  data.py                load target + exog, transforms, covariate projection, IMF WEO fetch
  forecast.py            forecast_series: shared by countries and the direct regional benchmark
  models.py              model registry (build_models), fit_predict, AO benchmark
  evaluation.py          rolling-origin backtest -> leaderboard
  ensemble.py            full-series refit, eligibility gate, ensemble, drivers
  global_model.py        one model trained across all countries, blended into each ensemble (CPI)
  metrics.py             Theil U2, skill score, Diebold-Mariano, bootstrap CI
  output.py              bottom-up regional medians
  regional.py            regional benchmark (direct + naive vs bottom-up) and md_ check
  report.py              HTML report and Excel dump
  passthrough.py         pass-through ARDL, shock responses and checks
  passthrough_report.py  pass-through HTML report and Excel
scripts/                 one refresher/fetcher per data source + the standalone WEO comparison
data/                    input workbooks (see docs/DATA.md); data/backups/ is git-ignored
outputs/                 run outputs (diagnostics/ is git-ignored)
docs/                    CLI, data, config and runbook references; research notes
  es/                    Spanish translations of README, ARCHITECTURE and the four references
```

## Reading order

New to the project? Read the documents in this order:

1. **This README:** what the pipeline does, setup, and the one command per round.
2. **[docs/RUNBOOK.md](docs/RUNBOOK.md):** run a round end to end, check the report before
   sharing it, and fix common failures.
3. **[ARCHITECTURE.md](ARCHITECTURE.md):** why the code is shaped the way it is, and the decisions
   that move the numbers. Read it before changing anything that affects the forecasts.
4. **[docs/DATA.md](docs/DATA.md):** what is in each workbook, where it comes from, and the open
   data issues.
5. **[docs/CONFIG.md](docs/CONFIG.md):** every key in `configs/*.yaml`, for when you change
   countries, regions, models or thresholds.
6. **[docs/CLI.md](docs/CLI.md):** a reference to look things up in: every command, flag and file
   it reads or writes.
7. **[docs/research/](docs/research/)** (optional): the Phillips-curve findings and the project
   retrospective.

The same documents are in Spanish in [docs/es/](docs/es/README.md).

## Documentation

| Doc | Read it when you want to… |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | understand *why* the code is shaped the way it is: module map, the ~10 methodology decisions that move the numbers, known warts |
| [docs/CLI.md](docs/CLI.md) | look up any command, its flags, and what it reads and writes |
| [docs/DATA.md](docs/DATA.md) | know what is in each workbook in `data/`, sheet conventions, and what is refreshed automatically vs by hand |
| [docs/CONFIG.md](docs/CONFIG.md) | change countries, regions, horizon, models or targets in `configs/*.yaml` |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | do a production run end to end, check the output, and fix common failures |
| [docs/research/](docs/research/) | read the Phillips-curve findings and the project retrospective |
| [docs/es/](docs/es/README.md) | read all of the above in Spanish (translations; English is the reference) |

## Validation

There is no automated test suite yet. To validate a change, run the pipeline on a small `countries`
subset in a copy of the config, then inspect the resulting `*_report_<date>.html` (see the RUNBOOK
checklist).

## License

See [LICENSE](LICENSE).
