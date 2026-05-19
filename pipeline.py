print("importing libraries and modules...")
from src.data import load_config, load_country, apply_transform, build_future_covariates
from src.models import Path
from src.evaluation import evaluate_models
from src.ensemble import ensemble, select_exog
from src.output import plot_country_diagnostic, display_results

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

    # Build future exogenous values from train (VIF pruning happens here)
    future_cov_train = build_future_covariates(country, train, config)

    # Significance-prune: drop exog that don't predict the target in-sample
    kept_cols = select_exog(train, future_cov_train)
    if list(kept_cols) != list(future_cov_train.components):
        future_cov_train = build_future_covariates(country, train, config, kept_cols=kept_cols)

    # Adjust train and test series to match the start of exogenous variables
    effective_start = future_cov_train.start_time()

    series = series[series.index >= effective_start]
    train = train[train.index >= effective_start]
    test = test[test.index >= effective_start]


    #Feed inputs into dictionary and evaluate models

    eval_inputs = {}
    eval_inputs["series_raw"] = series_raw
    eval_inputs["series"] = series
    eval_inputs["train"] = train
    eval_inputs["test"] = test
    eval_inputs["future_cov_train"] = future_cov_train

    leaderboard = evaluate_models(model_names, eval_inputs, config)


    results = ensemble(country, series_raw, series, leaderboard, config, kept_cols = kept_cols, print_summary=True)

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
    plots = {}

    #call run country method for each country, display results in cmd line, plot diagnostics and save to the diagnostics folder.
    #if any of the above fails, print the error and try the next country
    for c in config['countries']:
        print(f"\n ===== Running {c} =====")
        try:
            results[c] = run_country(c, config)
            r = results[c]

            display_results(r, config)

            plots[c] = plot_country_diagnostic(
                config['target']['label'],
                r["country"],
                r["history"],
                r["fcs"],
                r["best_model"],
                r["log_gdp"],
                ensemble_key="ensemble",
                history_months=36,
                html_path=f"{output_dir}/{c}.html",
                png_path=f"{output_dir}/{c}.png",
                )

        except Exception as e:
            import traceback; traceback.print_exc()
            results[c] = None
