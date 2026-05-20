print("importing libraries and modules...")
from src.data import load_config, load_country, apply_transform, build_future_covariates
from src.models import Path
from src.evaluation import evaluate_models
from src.ensemble import ensemble, select_exog
from src.output import display_results
from src.report import build_html_report, build_excel_dump

import argparse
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
    n_test = config["parameters"]["test"]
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

    train, test = series[:-n_test], series[-n_test:]

    # Build two covariate sets:
    #   - cov_ml:    VIF-only, wider set for tree/linear models that select features internally
    #   - cov_arima: VIF + significance-pruned, parsimonious set for ARIMA to help MLE convergence
    cov_ml_train = build_future_covariates(country, train, config)
    ml_cols = list(cov_ml_train.components)

    arima_cols = select_exog(train, cov_ml_train)
    if list(arima_cols) != ml_cols:
        cov_arima_train = build_future_covariates(country, train, config, kept_cols=arima_cols)
    else:
        cov_arima_train = cov_ml_train

    # Trim series to the more restrictive (ML) covariate start so all models share the same window
    effective_start = cov_ml_train.start_time()
    series = series[series.index >= effective_start]
    train  = train[train.index >= effective_start]
    test   = test[test.index >= effective_start]

    eval_inputs = {
        "series_raw":       series_raw,
        "series":           series,
        "train":            train,
        "test":             test,
        "future_cov_arima": cov_arima_train,
        "future_cov_ml":    cov_ml_train,
    }

    leaderboard, test_residuals = evaluate_models(model_names, eval_inputs, config)

    results = ensemble(country, series_raw, series, leaderboard, config,
                       arima_cols=arima_cols, ml_cols=ml_cols,
                       test_residuals=test_residuals, print_summary=True)

    return results

if __name__ == "__main__":
    # create argument parser to allow user to pass in config path from cmd line (e.g. "python pipeline.py --config configs//gdp.yaml")
    parser = argparse.ArgumentParser(description="Run forecasting pipeline for all countries")
    parser.add_argument("--config", required=True, help="Path to config file")

    #read config path from argument and load config file
    args = parser.parse_args()

    print("***** LOADING CONFIG FILE *****")
    config = load_config(args.config)

    #create new folder for diagnostics imgs each run
    run_id = datetime.now().strftime("%Y-%m-%d_%H%M")

    output_dir = Path(config["paths"].get("diag_dir", "diagnostics"))/ run_id
    output_dir.mkdir(parents=True, exist_ok=True)


    results = {}

    # Run all countries, print console summaries.  Charts/diagnostics are
    # rendered into the consolidated report.html below — no per-country files.
    for c in config['countries']:
        print(f"\n ===== Running {c} =====")
        try:
            results[c] = run_country(c, config)
            display_results(results[c], config)
        except Exception as e:
            import traceback; traceback.print_exc()
            results[c] = None

    # Consolidated deliverables across all countries
    report_path = output_dir / "report.html"
    excel_path  = output_dir / "forecasts.xlsx"
    try:
        build_html_report(results, config, report_path)
        print(f"\nHTML report written to {report_path}")
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"  [report failed: {e}]")
    try:
        build_excel_dump(results, config, excel_path)
        print(f"Excel data dump written to {excel_path}")
    except Exception as e:
        import traceback; traceback.print_exc()
        print(f"  [excel failed: {e}]")
