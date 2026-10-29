print("importing libraries and modules...")
from src.data import load_config, load_country, apply_transform, fetch_weo_forecasts
from src.models import Path
from src.forecast import forecast_series
from src.output import display_results, aggregate_regions, display_region_aggregates, add_scenarios
from src.regional import add_regional_benchmark, display_regional_benchmark
from src.global_model import apply_global
from src.report import build_html_report, build_excel_dump, build_forecast_tables, output_names

import argparse
import pandas as pd
from datetime import datetime


def run_country(country, config):
    """Full pipeline for one country with global covariates.
    1. Load the time series for the country and split into train/test
    2. Build future exogenous values if exogenous values exist
    3. Build the selected models and fit and predict time series for each
    4. if no error, conduct eval (rmse & mae) and add metrics to bakeoff dict
    5. Sort & Rank and assign to leaderboard variable
    6. Select best performing subset, fit and predict on full data
    7. Populate forecast dictionary, add ensemble dataframe
    8. Return results

    """
    # Unpack required parameters from config
    model_names = config["models"]
    # force_naive countries (e.g. Venezuela, in hyperinflation) skip the model
    # bakeoff entirely and forecast with naive_seasonal only. They must stay in
    # the panel so regional medians have the right composition, but no model can
    # sensibly fit hyperinflation-scale data — and since they only ever sit at
    # the extreme of the cross-country distribution, never the median, a naive
    # carry-forward keeps the count/rank correct without polluting the run.
    if country in (config.get("force_naive") or []):
        model_names = ["naive_seasonal"]
        print(f"  [force_naive] {country} restricted to naive_seasonal")
    transform = config["target"]["transform"]
    freq = config["target"]["frequency"]

    print(f"  loading {country}")
    series_raw = load_country(country, config)
    transformed = apply_transform(series_raw, transform, freq)

    #Transform target series as needed, and split into train/test

    if transform == "log":
        log_gdp = transformed
        series = log_gdp.diff().dropna()  # convert to qoq pct change
    else:
        series = transformed

    # Internal NaN gaps (ragged country reporting, or a recent vintage missing
    # intermediate months) break model fitting — naive/ARIMA propagate NaN and
    # the whole forecast comes back NaN, dropping the country from every median.
    # Interpolate gaps for FITTING, but keep the original gappy series for the
    # regional median so the observed median stays NaN-excluded and reconciles
    # with CEPAL's published md_* (which also drops months a country didn't report).
    series_observed = series.copy()
    if freq == "M":
        series = series.interpolate(method="time", limit_area="inside")

    # Observed target in YoY % (the units regional medians are taken in): CPI is
    # already YoY; GDP levels -> 4-quarter % change.
    if transform == "log":
        observed_yoy = (series_raw.pct_change(4) * 100).dropna()
    else:
        observed_yoy = series_observed

    # Horizon, covariates, rolling-origin backtest and ensemble are shared with
    # the direct regional forecasts — see src/forecast.py.
    return forecast_series(country, series_raw, series, series_observed, config,
                           model_names, observed_yoy=observed_yoy)

def _stale_countries(wb, config, no_data):
    """{iso: last observation} for countries whose data ends more than
    parameters.max_stale_periods target periods before the newest country's.
    A model fitted to data that old forecasts mostly the past, so these are skipped
    and reported as stale rather than failed. No key = no check."""
    n = (config.get("parameters") or {}).get("max_stale_periods")
    if not n:
        return {}
    alias = config.get("country_aliases") or {}
    dates = pd.to_datetime(wb[config["paths"]["date_col"]])
    last = {c: dates[wb[alias.get(c, c)].notna().values].max()
            for c in config["countries"] if c not in no_data}
    last = {c: d for c, d in last.items() if pd.notna(d)}
    if not last:
        return {}
    newest = max(last.values())
    step = 3 if config["target"]["frequency"] == "Q" else 1
    behind = lambda d: ((newest.year - d.year) * 12 + newest.month - d.month) // step
    return {c: d for c, d in last.items() if behind(d) > n}


def main(config_path, output_dir=None):
    """Run every country, the regional selection, and write report + Excel.
    Returns {"output_dir", "failed" (countries that raised), "report_ok", "excel_ok"}."""
    print("***** LOADING CONFIG FILE *****")
    config = load_config(config_path)

    print("[WEO] fetching IMF forecasts ...")
    weo = fetch_weo_forecasts(config["countries"],
                              indicator=config["target"].get("weo_indicator", "PCPIPCH"))
    print(f"[WEO] {len(weo)} countries loaded")
    # December-on-December WEO figures, comparable point for point with the monthly
    # forecast line in the regional charts (CPI only: GDP has no WEO equivalent).
    eop_ind = config["target"].get("weo_eop_indicator")
    weo_eop = fetch_weo_forecasts(config["countries"], indicator=eop_ind) if eop_ind else {}

    # One folder per run; a second run in the same minute gets a suffix instead
    # of overwriting the first.
    if output_dir is None:
        base = Path(config["paths"].get("diag_dir", "diagnostics"))
        run_id = datetime.now().strftime("%Y-%m-%d_%H%M")
        output_dir, n = base / run_id, 2
        while output_dir.exists():
            output_dir, n = base / f"{run_id}_{n}", n + 1
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    results = {}

    # Run all countries, print console summaries.  Charts/diagnostics are
    # rendered into the consolidated report.html below — no per-country files.
    # Countries listed in the config but with no column in the target workbook (e.g.
    # GDP for HTI/ATG/BRB: no quarterly source) are skipped as "no data", not failures.
    _wb = pd.read_excel(config["paths"]["data"], sheet_name=config["paths"]["sheet"])
    _alias = config.get("country_aliases") or {}
    no_data = [c for c in config['countries'] if _alias.get(c, c) not in _wb.columns]
    if no_data:
        print(f"[no data] no column in {config['paths']['data']} for: {', '.join(no_data)} — skipped")
    stale = _stale_countries(_wb, config, no_data)
    if stale:
        print("[stale] last observation more than "
              f"{config['parameters']['max_stale_periods']} periods behind the panel — skipped: "
              + ", ".join(f"{c} ({d:%Y-%m})" for c, d in stale.items()))

    for c in config['countries']:
        if c in no_data or c in stale:
            continue
        print(f"\n ===== Running {c} =====")
        try:
            results[c] = run_country(c, config)
        except Exception as e:
            import traceback; traceback.print_exc()
            results[c] = None
            continue
        try:
            display_results(results[c], config)
        except Exception as e:
            print(f"  [display error: {e}]")

    # Published regional forecasts = bottom-up median of the country forecasts.
    # add_regional_benchmark only scores them against a direct forecast of the
    # regional median and naive (and checks vs CEPAL's md_*); it never replaces them.
    # Global stage (CPI, config global_model): one model trained across all countries,
    # blended into each country's ensemble forecast and backtest before the medians.
    global_model = apply_global(results, config)
    region_results = aggregate_regions(results, config)
    region_results = add_regional_benchmark(region_results, results, config, global_model)
    region_results = add_scenarios(region_results, results, config)
    display_region_aggregates(region_results)
    display_regional_benchmark(region_results)

    # Save everything the report needs, so it can be rebuilt without re-forecasting
    # (python scripts/rebuild_report.py <run folder>).
    try:
        import pickle
        with open(output_dir / "results.pkl", "wb") as f:
            pickle.dump({"results": results, "region_results": region_results,
                         "config": config, "weo": weo, "weo_eop": weo_eop, "stale": stale}, f)
    except Exception as e:
        print(f"  [results.pkl not saved: {e}]")

    # Consolidated deliverables across all countries
    names = output_names(config, output_dir)
    report_path = names["report"]
    excel_path  = output_dir / "forecasts.xlsx"
    report_ok = excel_ok = False
    try:
        build_html_report(results, config, report_path, region_results=region_results, weo=weo,
                          stale=stale, weo_eop=weo_eop)
        print(f"\nHTML report written to {report_path}")
        report_ok = True
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"  [report failed: {e}]")
    try:
        build_excel_dump(results, config, excel_path, region_results=region_results)
        print(f"Excel data dump written to {excel_path}")
        excel_ok = True
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"  [excel failed: {e}]")
    try:
        build_forecast_tables(results, config, names["tables"],
                              region_results=region_results, weo=weo)
        print(f"Forecast tables written to {names['tables']}")
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"  [forecast tables failed: {e}]")

    return {"output_dir": output_dir,
            "failed": [c for c, r in results.items() if r is None],
            "no_data": no_data,
            "stale": stale,
            "report_ok": report_ok, "excel_ok": excel_ok}


if __name__ == "__main__":
    # create argument parser to allow user to pass in config path from cmd line (e.g. "python pipeline.py --config configs//gdp.yaml")
    parser = argparse.ArgumentParser(description="Run forecasting pipeline for all countries")
    parser.add_argument("--config", required=True, help="Path to config file")
    args = parser.parse_args()
    main(args.config)
