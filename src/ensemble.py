import pandas as pd

from statsmodels.tsa.arima.model import ARIMA as SMARIMA

from src.data import build_future_covariates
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

def ensemble(country, series, leaderboard, config, print_summary=True):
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
    horizon = config["parameters"]["horizon"]
    valid = leaderboard.dropna(subset=["rmse_yoy_pp"]).index.tolist()
    fcs = {}

    # Build covariates from FULL series for final forecast
    future_cov_full = build_future_covariates(series, config)

    for name in valid:
        m = build_models(valid, config)[name]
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

    ensemble_members = [n for n in valid if n in fcs and n != "naive_seasonal"]
    if ensemble_members:
        fcs["ensemble"] = (pd.concat([fcs[n] for n in ensemble_members], axis=1)
                             .mean(axis=1))

    best_model = leaderboard.index[0]

    return {
        "country":     country,
        "leaderboard": leaderboard,
        "best_model":  best_model,
        "fcs":         fcs,
        "history":     series,
        "future_cov":  future_cov_full,
    }
