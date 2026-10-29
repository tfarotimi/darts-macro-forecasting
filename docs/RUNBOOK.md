# Runbook

How to produce and check a forecast round. For individual commands and flags, see
[CLI.md](CLI.md).

## The round: one command

Open a terminal **at the repo root** in the **base miniconda** env (not `cepal`). Close the
`data/*.xlsx` workbooks in Excel; preflight stops if one is open.

1. **Preview.** Every data step runs in dry-run mode; nothing is written and nothing is forecast.

   ```bash
   python run_round.py --config configs/cpi.yaml --dry-run
   ```

   Read each step's report:
   - CPI: new months, revised countries, and countries the hub lacks.
   - GDP: the per-country source table, and any rejected sources.
   - Fetchers: `replaced / kept` for each sheet. A line saying **"NOT adopted: … new column(s)"**
     is normal. It lists covariates available at the source that this round won't add.

2. **Run.**

   ```bash
   python run_round.py --config configs/cpi.yaml
   ```

   ```bash
   python run_round.py --config configs/gdp.yaml
   ```

   The round summary at the end lists every step with OK, WARN or FAIL. The run folder holds
   `<cpi|gdp>_report_<date>.html`, `<cpi|gdp>_forecast_tables_<date>.xlsx`, `forecasts.xlsx`, `weo_comparison.html` (CPI), `round.log`, `inputs/` and
   `manifest.json`.

3. **Commit the data vintage.** You commit manually:

   ```bash
   git add data/lac_cpi.xlsx data/lac_gdp.xlsx data/lac_exog.xlsx
   ```

4. **Check the report** with the checklist below before sharing it.

**You don't need to run anything in DDE-Data-Hub first.** The forecast's recent CPI comes from the
hub's published table (central bank first, Alphacast for the rest). For CPI, the round:
- refreshes the hub's raw CPI and expectations caches (`refresh_hub.py`);
- then rebuilds the hub's table with the hub's ETL (`python -m src.etl.run_etl --no-email
  --no-load`) when it is more than 12 hours old. It writes the hub's `data/curated/` files, but
  sends no email and doesn't touch the SharePoint workbook.

The cache refresh:
- **It only spends Alphacast downloads when the data is stale.** The dry run prints the plan and
  `Alphacast downloads planned: N`.
- **It never runs `report.py` and never sends email.**

The free central-bank sources (Brazil's BCB Focus and Chile's BCCh) are refreshed every round. To
skip the hub step, pass `--no-hub-refresh`; to override the staleness rules, pass `--force-hub`.
If the hub CPI table is older than 35 days, the round stops; rebuild it, or pass
`--allow-stale-hub` to forecast anyway.

**Adopting new covariates.** This is a one-off decision, not part of the routine round:
1. Run `python run_round.py --config configs/cpi.yaml --adopt-new-covariates`.
2. Compare its leaderboards and regional lines against the previous round's run folder.
3. Commit if you keep it.

Later rounds refresh the new columns automatically.

## Pre-share checklist

**Round summary / `round.log`:**
- [ ] No `FAIL`. Any `WARN` is understood: a failed fetch means that covariate kept last round's
      values.
- [ ] `forecast` lists no failed countries. A failed country is **missing from every regional
      median**; search `round.log` for `Traceback`.
- [ ] `[WEO] fetch failed` doesn't appear. If it does, the report has no IMF comparison.

**Top of the report (`*_report_<date>.html`):**
- [ ] **Key figures:** each region's latest actual is the month you expect, and the forecast years
      look plausible next to the IMF column.
- [ ] **Countries vs IMF chart:** look at the countries with the longest lines (the biggest gaps).

**Annex C (regional benchmark), in the report:**
- [ ] The published bottom-up RMSE beats naive for every region.
      If direct is much better *and* the DM p-value is low (< 0.05) for a region, note it; it is
      a modelling signal, though the published number stays bottom-up.
- [ ] **`md_ check`**: our observed median vs CEPAL's published `md_*` over the last 24 months.
      Below ~0.3pp is a vintage nuance. A jump compared with last round means a country's source
      data changed; see [DATA.md](DATA.md#precedence-and-vintages).
- [ ] The regional line joins the forecast without a visible step. A step usually means a member
      country failed.

**Annex F (CPI scenarios), in the report:**
- [ ] Oil +20% and the depreciation raise regional inflation, and oil −20% lowers it. A region
      with the wrong sign, or one country with a large wrong-signed change in the by-country
      table, points to a spurious covariate coefficient in that country's models.
- [ ] A region showing ~0 usually has a no-change or covariate-free median country. That is
      expected, not a bug ([CONFIG.md](CONFIG.md#scenarios)).

**Country details (and annex E for the model detail):**
- [ ] Each country's last actual is the period you expect. For GDP, compare against the refresh
      table.
- [ ] Note which countries fell back to **naive**. A sudden jump in that count from last round is
      a signal.
- [ ] No flat-lining forecasts (degenerate trees) or implausible deflation. The gate should
      already exclude both.
- [ ] VEN is naive by design (`force_naive`).
- [ ] GDP: the report header's "Not forecast, data too old" line names only the countries you
      expect (today VCT).

**Against WEO:**
- [ ] In `weo_comparison.html`, investigate any country more than 2pp from WEO. The usual causes
      are a data error or a stale last observation.

## Comparing with older runs

- **Runs before 2026-10-27 16:00** projected oil and the other market prices by extrapolating their
  12-month change (a past rise kept going), let `linreg`/`random_forest` use the next 11 months'
  covariates, and let theta and ETS fit seasonal patterns that 12-month inflation doesn't have.
  Fixed together (ARCHITECTURE.md): backtest accuracy is unchanged (median 2.00 → 2.03pp without
  ARG, VEN, HTI, SUR), but the forecasts no longer rise through 2027 (R01 Dec 2027 4.26 → 3.94%;
  Brazil 2027 6.2 → 3.7%).
- **Runs before 2026-10-27** scored the backtest with the covariates' actual future values, so
  covariate models looked better than they could be in real time, and computed DM p-values as if
  multi-step errors were independent. From 2026-10-27: CPI median backtest error 1.92 → 2.16pp,
  reliability ratings 9/18/6 → 2/22/9 (high/medium/low). GDP backtests also leave out 2020Q1–2021Q4
  from the scores (shown separately), so GDP RMSEs are not comparable across that date. Forecast
  levels moved little except where ensemble membership changed (CPI R01 2027 4.04 → 4.24%).
- **GDP runs before 2026-10-14** computed the horizon in months and applied it to quarterly steps,
  forecasting about 3× too far. Their "IMF WEO" figures were CPI inflation, and their inputs mixed
  SA and NSA series. Don't compare them with current runs.
- **Runs before 2026-10-26** held every covariate flat at its last value over the forecast (the
  ARIMA projection always failed silently), and entered oil, food and DXY as one month's change
  and UST10Y as a monthly change. From 2026-10-26 they take the target's form (DATA.md), which changes which
  covariates survive the screens and the forecasts that use them.
- **GDP runs before 2026-10-26** built the regional medians from each country's last-fitted model
  instead of its published (ensemble) forecast, by up to 1.2pp. Country figures were right;
  regional GDP figures from those runs shouldn't be used. CPI runs were not affected.
- **CPI runs before 2026-10-14** spliced CEPAL's `md_*` into the observed regional history, used
  the Phillips-curve gap sheets as covariates for BRA/CHL/COL/MEX/PER and ARG's manual sheets for
  ARG, Regional lines can differ for either reason.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ImportError … statsforecast` | Running in the `cepal` env | Switch to base miniconda; `pip install -r requirements.txt` |
| Preflight: `open in Excel` | A workbook is open | Close it and rerun |
| `hub cache age` step: `hub cache is N days old and was not refreshed` | The hub refresh step failed (see its output: Alphacast keys exhausted, network) | Fix and rerun, or `--allow-stale-hub` |
| Hub step plans 0 downloads but CPI still looks behind | Cache pulled recently, and Alphacast itself hasn't published newer months | Expected; it retries after 7 days. `--force-hub` to pull anyway |
| `DDE-Data-Hub not found` / `Hub cache not found` | `DDE_HUB_ROOT` wrong | Set `DDE_HUB_ROOT` to the hub checkout |
| `Hub expectations panel not found` | Hub expectations workflow never run | `python -m workflows.expectations` in DDE-Data-Hub |
| GDP refresh: `UNCHANGED, all sources rejected` | Source disagrees with the file, or has a break | Expected for SLV and JAM, and for ECU and LCA while CEPALSTAT is truncated (see [DATA.md](DATA.md#open-data-issues)) |
| GDP refresh: a previously automated country is now rejected | The source revised or broke its series | Inspect that source; the file keeps its last values meanwhile |
| GDP refresh `WARN`: `CEPALSTAT returned only N countries` | CEPALSTAT's API is returning a truncated response (since 2026-10-19 it stops at Costa Rica) | Non-fatal. Countries it misses fall back to IMF, or keep their values; no series is shortened. Rerun when CEPALSTAT serves the full set again |
| GDP refresh: `ends …, before the file` | The source lags the data already in the file | Expected; the file keeps its newer data |
| `[stale] … skipped` / `skipped, data too old to forecast` | A country's data ends more than `max_stale_periods` behind the panel (VCT) | Expected. It's named in the report header and left out of the medians |
| A fetch step `WARN` with `request failed` | API down or rate-limited | Non-fatal; rerun later or just that script |
| `GSCPI failed: Excel file format cannot be determined` | NY Fed file at the URL changed | Non-fatal; update `EXTERNAL` in `fetch_global_exog.py` |
| A region's benchmark shows `direct forecast failed` | Regional series too short or a fit error | Reference only; the published bottom-up median is unaffected. See `round.log` |
| A country comes back all-NaN, or vanishes from medians | Long trailing NaN run, or a non-numeric cell in its target column | Check the column in the target workbook |
| `[backtest] <model> failed at origin <YYYY-MM>: …` | The model couldn't fit at that backtest origin | It is scored on its other windows (dropped if none). Read the message; for a traceback, rerun that country in a dev config with `debug=True` in `fit_predict` |
| `[backtest] covariates failed at origin …` / `[regional backtest] …` | Rebuilding the covariates from data up to that origin raised an error | Covariate models fail at that origin and are scored on the rest. Read the message |
| `[fit-failed] <model>: …` | The final full-series refit failed | The model is left out of the forecast and listed with the reason in annex E |
| A fetch step `WARN` with `[warn] not refreshed (pipeline covariates): …` | A covariate the pipeline uses failed to download | It keeps its old values and is projected from its last month. Rerun that script once the source is back |
| `[projection failed for <covariate> …; carrying last value]` | The covariate's ARIMA projection raised an error | That covariate is held flat for that country. Check the message; usually a library change |
| `KeyError: '<ISO>'` in `load_country` | Country in config has no data column (e.g. HTI for GDP) | Expected for countries with no source; or add a `country_aliases` entry |

## Housekeeping

- Old run folders under `outputs/diagnostics/` can be deleted whenever you like. Each one is
  self-contained, with its own `inputs/`.
- `data/backups/` grows by one file per refresh step. Prune it now and then, since git history is
  the long-term backup.
