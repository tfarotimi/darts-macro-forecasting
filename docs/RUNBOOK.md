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

**You don't need to run anything in DDE-Data-Hub first.** For CPI, the round's first data step
(`refresh_hub.py`) refreshes the hub's CPI and expectations caches itself:
- **It only spends Alphacast downloads when the data is stale.** The dry run prints the plan and
  `Alphacast downloads planned: N`.
- **It never runs `report.py` and never sends email.**

The free central-bank sources (Brazil's BCB Focus and Chile's BCCh) are refreshed every round. To
skip the hub step, pass `--no-hub-refresh`; to override the staleness rules, pass `--force-hub`.
If the hub cache is still older than 35 days after that step, the round stops; pass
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

**Country details (and annex E for the model detail):**
- [ ] Each country's last actual is the period you expect. For GDP, compare against the refresh
      table.
- [ ] Note which countries fell back to **naive**. A sudden jump in that count from last round is
      a signal.
- [ ] No flat-lining forecasts (degenerate trees) or implausible deflation. The gate should
      already exclude both.
- [ ] VEN is naive by design (`force_naive`).

**Against WEO:**
- [ ] In `weo_comparison.html`, investigate any country more than 2pp from WEO. The usual causes
      are a data error or a stale last observation.

## Comparing with older runs

- **GDP runs before 2026-10-14** computed the horizon in months and applied it to quarterly steps,
  forecasting about 3× too far. Their "IMF WEO" figures were CPI inflation, and their inputs mixed
  SA and NSA series. Don't compare them with current runs.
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
| GDP refresh: `UNCHANGED, all sources rejected` | Source disagrees with the file, or has a break | Expected for PAN/BHS/JAM/GUY (see [DATA.md](DATA.md#open-data-issues)) |
| GDP refresh: a previously automated country is now rejected | The source revised or broke its series | Inspect that source; the file keeps its last values meanwhile |
| A fetch step `WARN` with `request failed` | API down or rate-limited | Non-fatal; rerun later or just that script |
| `GSCPI failed: Excel file format cannot be determined` | NY Fed file at the URL changed | Non-fatal; update `EXTERNAL` in `fetch_global_exog.py` |
| A region's benchmark shows `direct forecast failed` | Regional series too short or a fit error | Reference only; the published bottom-up median is unaffected. See `round.log` |
| A country comes back all-NaN, or vanishes from medians | Long trailing NaN run, or a non-numeric cell in its target column | Check the column in the target workbook |
| Every model is "skipped" for a country | The model loop swallows exceptions (ARCHITECTURE §5) | Rerun that country in a dev config and pass `debug=True` to `fit_predict` |
| `KeyError: '<ISO>'` in `load_country` | Country in config has no data column (e.g. HTI for GDP) | Expected for countries with no source; or add a `country_aliases` entry |

## Housekeeping

- Old run folders under `outputs/diagnostics/` can be deleted whenever you like. Each one is
  self-contained, with its own `inputs/`.
- `data/backups/` grows by one file per refresh step. Prune it now and then, since git history is
  the long-term backup.
