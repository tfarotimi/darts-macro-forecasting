import pandas as pd
import numpy as np
from statsmodels.tsa.arima.model import ARIMA as SMARIMA

from src.data import build_future_covariates, reconstruct_levels
from src.models import build_models, fit_predict


def print_sarimax_summary(model, series, future_cov=None):
    """Refit AutoARIMA order with statsmodels for a full summary table."""

    fitted = model.model.model_
    p, q, P, Q, s, d, D = fitted["arma"]
    seasonal_order = (P, D, Q, s) if s > 1 else (0, 0, 0, 0)

    exog = None
    if future_cov is not None:
        # Convert darts TimeSeries to DataFrame, then align to series index
        exog = future_cov.to_dataframe().loc[series.index]


    sm_fit = SMARIMA(
        series, exog=exog,
        order=(p, d, q),
        seasonal_order=seasonal_order,
    ).fit()

    print(sm_fit.summary())
    return sm_fit

def ensemble(country, series_raw, series, leaderboard, config, print_summary=True):
    """
    Forecast using full series and best-performing models. Display sarimax summary,

    Returns:
        country,
        metrics of best performing models,
        best model,
        all forecasts,
        history (preceding  2years),
        arima-projected exogenous variable forecasts used in forecast

    """

    target_lbl = config["target"]["label"]
    horizon = config["parameters"]["horizon"]
    test = config["parameters"]["test"]
    valid = leaderboard.dropna(subset=["rmse_yoy_pp"]).index.tolist()

    fcs = {}
    annual = {}
    yoy_df = {}

    # Build covariates from FULL series for final forecast
    future_cov_full = build_future_covariates(series, config)


    val_models = build_models(valid, config)

    for name in valid:
        m = val_models[name]
        model, fc = fit_predict(m, series, horizon, future_cov_full)

        if isinstance(fc, Exception):
            continue

        if name == "auto_arima" and print_summary:
            print(f"\n  --- SARIMAX summary for {country} ---")
            try:
                print_sarimax_summary(model, series, future_cov_full)
            except Exception as e:
                print(f"  [summary failed: {e}]")

        fcs[name] = fc.to_series()

        if target_lbl == 'gdp_yoy':

            log_gdp = series_raw.copy()
            log_gdp_tr = log_gdp[:-test]

            anchor_full = float(log_gdp.iloc[-1])

            fc = fcs[name]

            full = reconstruct_levels(anchor_full, fc, log_gdp)
            yoy = full.pct_change(4) * 100
            ann = yoy.groupby(yoy.index.year).mean()
            annual[name] = {
                2025: ann.get(2025, np.nan),
                2026: ann.get(2026, np.nan),
                2027: ann.get(2027, np.nan),
            }
            yoy_df[name] = pd.DataFrame(yoy).dropna()["2026-01-01":"2027-12-31"]

    annual_df = pd.DataFrame(annual).T
    best_model = leaderboard.index[0]


    ensemble_members = [n for n in valid if n in fcs and n != "naive_seasonal"]
    if ensemble_members:
        fcs["ensemble"] = (pd.concat([fcs[n] for n in ensemble_members], axis=1)
                             .mean(axis=1))

    best_model = leaderboard.index[0]

    return {
        "country":     country,
        "yoy": yoy_df,
        "leaderboard": leaderboard,
        "annual":annual_df,
        "best_model":  best_model,
        "log_gdp": log_gdp,
        "fcs":         fcs,
        "history":     series,
        "future_cov":  future_cov_full,
    }
