"""
Per-series forecasting core, shared by countries (pipeline.run_country) and by
the direct regional forecasts (src/regional.py).

forecast_series takes an already-loaded, already-transformed series and runs
the stages that are identical for any entity: dynamic horizon, covariate build
+ selection, rolling-origin backtest, eligibility-gated ensemble. It also
attaches the backtest inputs (`bt`) so the regional bottom-up-vs-direct
benchmark can refit the same headline models at common calendar origins.
"""
import pandas as pd

from src.data import build_future_covariates
from src.evaluation import evaluate_models
from src.ensemble import ensemble, select_exog


def forecast_series(name, series_raw, series, series_observed, config,
                    model_names, observed_yoy=None, print_summary=True):
    """Backtest + ensemble one series.

    name            country or region code (also used to look up {name}_M/_Q
                    covariate sheets — regions have none, so they get global only)
    series_raw      untransformed target (levels for GDP)
    series          model-space series (gap-interpolated for monthly)
    series_observed model-space series with original gaps (CPI regional median)
    observed_yoy    observed target in YoY % units, used for regional medians
    """
    freq = config["target"]["frequency"]

    # Convergence-to-target candidate: only for CPI countries with an official
    # target, or else a documented implied anchor (dollarised / pegged economies,
    # NIC's crawl). Regions, GDP and countries with neither don't get it.
    target = None
    if config["target"]["label"] == "cpi_yoy":
        target = (config.get("country_target") or {}).get(name)
        if target is None:
            target = (config.get("implied_anchor") or {}).get(name)
    if target is None:
        model_names = [m for m in model_names if m != "target_ar"]
    config = {**config, "_target_value": target}

    # Dynamic horizon: every country forecasts through the common end date so
    # regional medians have consistent composition throughout the forecast window.
    # Count steps in the target's own frequency (months for CPI, quarters for GDP)
    # — a month count applied to quarterly steps would forecast ~3x too far.
    forecast_end = pd.Timestamp(config["parameters"].get("forecast_end", "2027-12-01"))
    pfreq = "Q" if freq == "Q" else "M"
    horizon = (forecast_end.to_period(pfreq) - series.index[-1].to_period(pfreq)).n
    if horizon < 1:
        horizon = config["parameters"]["horizon"]
    config = {**config, "parameters": {**config["parameters"], "horizon": horizon}}

    # Covariates for the production forecast are selected (VIF, then the AutoARIMA
    # significance screen) on the full series. The backtest repeats the same
    # selection at each origin on the data available then (evaluation.py), so it
    # scores the whole procedure. Until 2026-10-27 selection used the series minus
    # its last `parameters.test` periods, a leftover of a fixed train/test split.
    cov_ml = build_future_covariates(name, series, config)
    ml_cols = list(cov_ml.components)
    arima_cols = select_exog(series, cov_ml)
    print(arima_cols)

    # Trim series to the covariate start so all models share the same window
    series = series[series.index >= cov_ml.start_time()]

    eval_inputs = {
        "name":       name,
        "series_raw": series_raw,
        "series":     series,
    }

    leaderboard, test_residuals, errors_by_h, by_origin = evaluate_models(model_names, eval_inputs, config)

    results = ensemble(name, series_raw, series, leaderboard, config,
                       arima_cols=arima_cols, ml_cols=ml_cols,
                       test_residuals=test_residuals, print_summary=print_summary,
                       observed=series_observed, errors_by_h=errors_by_h)

    results["observed_yoy"] = observed_yoy
    results["backtest_errors"] = by_origin
    results["bt"] = {
        "name":       name,
        "series":     series,
        "series_raw": series_raw,
        "target_lbl": config["target"]["label"],
        "lags":       config["parameters"]["lags"],
        "config":     config,   # horizon-adjusted, so refits build the same models
    }
    return results
